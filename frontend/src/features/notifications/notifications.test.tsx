import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import type { Notification } from '@/lib/api/types'
import { notificationKeys } from '@/lib/query'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { mockApi, type MockReply } from '../trade/testing'
import { NotificationBell } from './NotificationBell'
import { NotificationsPage } from './NotificationsPage'
import { subjectPath } from './subject'

afterEach(() => vi.unstubAllGlobals())

const notice = (overrides: Partial<Notification>): Notification => ({ id: 1, kind: 'agent_paused', title: 'Agent was paused', body: 'Three failures', ref_type: 'agent', ref_id: '7', read_at: null, created_at: '2026-03-02T15:00:00Z', ...overrides })

const ITEMS = [notice({}), notice({ id: 2, kind: 'info', title: 'An old notice', ref_type: '', ref_id: '' })]

function server() {
  return mockApi((call) => {
    if (call.path === '/notifications') return { body: { items: ITEMS, next_cursor: null } }
    if (call.path === '/notifications/read') return { body: { updated: 1, unread: 1 } }
    return undefined
  })
}

const routes = (element: React.ReactNode) => [
  { path: '/start', element },
  { path: '/ai/agents/:id', element: <p>The agent</p> },
]

it('knows the page of every subject, and none where there is none', () => {
  const path = (ref_type: string, ref_id = '7', kind = 'info') => subjectPath({ kind, ref_type, ref_id })
  expect(path('account')).toBe('/simulator/accounts/7')
  expect(path('account', '7', 'liquidation')).toBe('/simulator/accounts/7?tab=orders')
  expect(path('competition')).toBe('/simulator/competitions/7')
  expect(path('competition', '7', 'competition_deleted')).toBeNull()
  expect(path('deployment')).toBe('/bots/7')
  expect(path('backtest')).toBe('/backtests/7')
  expect(path('optimization')).toBe('/backtests/optimizations/7')
  expect(path('analysis')).toBe('/ai/analyst/7')
  expect(path('agent_trial')).toBe('/ai/agents/trials/7')
  expect(path('proposal')).toBe('/ai/proposals')
  expect(path('market_data', '')).toBe('/admin/market-data')
  expect(path('', '')).toBeNull()
  expect(path('something new')).toBeNull()
})

it('leads from the list to the subject and marks the notice as read', async () => {
  const calls = server()
  renderRoutes(routes(<NotificationsPage />), { path: '/start' })
  const link = await screen.findByRole('link', { name: 'Agent was paused' })
  expect(screen.getByText('An old notice')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'An old notice' })).not.toBeInTheDocument()
  await userEvent.setup().click(link)
  expect(await screen.findByText('The agent')).toBeInTheDocument()
  await waitFor(() => expect(calls.find((call) => call.method === 'POST')?.body).toEqual({ ids: [1] }))
})

it('leads from the bell to the subject and closes the list', async () => {
  const calls = server()
  renderRoutes(routes(<NotificationBell />), { path: '/start' })
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Notifications, 2 unread' }))
  await user.click(await screen.findByRole('link', { name: 'Agent was paused' }))
  expect(await screen.findByText('The agent')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'See all notifications' })).not.toBeInTheDocument()
  await waitFor(() => expect(calls.find((call) => call.method === 'POST')?.body).toEqual({ ids: [1] }))
})

/** A server with `count` unread notices that keeps what is marked as read. `hold` can delay the answer to a list. */
function inbox(count: number, hold: (query: URLSearchParams) => Promise<unknown> | undefined = () => undefined) {
  const read = new Set<number>()
  const ids = Array.from({ length: count }, (_, index) => count - index)
  return mockApi(async (call): Promise<MockReply> => {
    if (call.path === '/notifications/read') {
      const { ids: chosen } = call.body as { ids: number[] | null }
      for (const id of chosen ?? ids) read.add(id)
      return { body: { updated: (chosen ?? ids).length, unread: count - read.size } }
    }
    await hold(call.query)
    const limit = Number(call.query.get('limit'))
    const rows = ids.filter((id) => (call.query.get('unread') !== 'true' || !read.has(id)) && id < Number(call.query.get('cursor') ?? Infinity))
    const items = rows.slice(0, limit).map((id) => notice({ id, title: `Notice ${id}`, ref_type: '', read_at: read.has(id) ? '2026-03-02T16:00:00Z' : null }))
    return { body: { items, next_cursor: rows.length > limit ? String(rows[limit - 1]) : null } }
  })
}

const menuOf = (id: number) => screen.findByRole('button', { name: `Actions: Notice ${id}` })

it('goes back to the unread ones before it when everything on a later page was read', async () => {
  let answer: (() => void) | undefined
  let slow = false
  inbox(51, (query) => (slow && query.get('limit') === '50' && !query.has('cursor') ? new Promise<void>((resolve) => { answer = resolve }) : undefined))
  const queryClient = createTestQueryClient()
  renderRoutes(routes(<NotificationsPage />), { path: '/start', queryClient })
  const user = userEvent.setup()
  await user.click(await screen.findByRole('radio', { name: 'Unread' }))
  await menuOf(51)
  await user.click(screen.getByRole('button', { name: 'Next' }))
  await user.click(await menuOf(1))
  slow = true
  queryClient.removeQueries({ queryKey: notificationKeys.lists(), type: 'inactive' }) // as after some minutes
  await user.click(await screen.findByRole('menuitem', { name: 'Mark as read' }))
  await waitFor(() => expect(answer).toBeDefined())
  expect(screen.queryByText('You are all caught up')).not.toBeInTheDocument()
  answer?.()
  expect(await menuOf(51)).toBeInTheDocument()
  expect(screen.getByText('Page 1 · 50 rows')).toBeInTheDocument()
})

it('keeps the keyboard at its place when a notice is marked as read', async () => {
  inbox(3)
  renderRoutes(routes(<NotificationsPage />), { path: '/start' })
  const user = userEvent.setup()
  ;(await menuOf(2)).focus()
  await user.keyboard('{Enter}')
  await screen.findByRole('menuitem', { name: 'Mark as read' })
  await user.keyboard('{Enter}')
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Actions: Notice 2' })).not.toBeInTheDocument())
  expect(await menuOf(1)).toHaveFocus()
})

it.each([
  ['page', <NotificationsPage key="page" />],
  ['bell', <NotificationBell key="bell" />],
])('leaves the keyboard on "Mark all as read" of the %s', async (where, element) => {
  const calls = inbox(2)
  renderRoutes(routes(element), { path: '/start' })
  const user = userEvent.setup()
  if (where === 'bell') await user.click(await screen.findByRole('button', { name: 'Notifications, 2 unread' }))
  const all = await screen.findByRole('button', { name: 'Mark all as read' })
  await waitFor(() => expect(all).not.toHaveAttribute('aria-disabled'))
  all.focus()
  await user.keyboard('{Enter}')
  await waitFor(() => expect(all).not.toHaveAttribute('aria-busy'))
  await waitFor(() => expect(all).toHaveAttribute('aria-disabled', 'true'))
  expect(all).toBeEnabled()
  expect(all).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1)
})
