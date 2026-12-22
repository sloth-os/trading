import { screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { AuditPanel } from './AuditPanel'

afterEach(() => vi.unstubAllGlobals())

it('names the account a failed sign-in was tried on, not as the one who did it', async () => {
  const entry = (id: number, user_id: number | null, meta: Record<string, unknown>) => ({ id, ts: '2026-12-22T10:00:00Z', action: 'user.login_failed', user_id, target_type: '', target_id: '', ip: '203.0.113.5', meta })
  mockApi(() => ({ body: { items: [entry(1, 7, { attempts: 12 }), entry(2, null, { unknown_name: true, attempts: 4 }), entry(3, null, { more_addresses: true, attempts: 900 })], next_cursor: null } }))
  renderRoutes([{ path: '/', element: <AuditPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  expect((await screen.findByText('Somebody, as user 7')).closest('tr')).toHaveTextContent('attempts: 12')
  expect(screen.getByText('Unknown name').closest('tr')).toHaveTextContent('attempts: 4')
  expect(screen.getByText('Many addresses').closest('tr')).toHaveTextContent('attempts: 900')
})
