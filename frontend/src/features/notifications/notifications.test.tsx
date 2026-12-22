import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import type { Notification } from '@/lib/api/types'
import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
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
