import { screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import type { AuditEntry } from './api'
import { AuditPanel } from './AuditPanel'

afterEach(() => vi.unstubAllGlobals())

const entry = (id: number, action: string, overrides: Partial<AuditEntry> = {}): AuditEntry => ({ id, ts: '2026-12-22T10:00:00Z', action, user_id: null, username: null, target_type: '', target_id: '', target_name: null, ip: '203.0.113.5', meta: {}, ...overrides })

/** The texts of the columns When, Action, By and Target of each row. */
async function rowsOf(...entries: AuditEntry[]) {
  mockApi(() => ({ body: { items: entries, next_cursor: null } }))
  renderRoutes([{ path: '/', element: <AuditPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  await screen.findAllByText(entries[0]!.action)
  return screen.getAllByRole('row').slice(1).map((row) => within(row).getAllByRole('cell').slice(2, 4).map((cell) => cell.textContent))
}

it('names the account a failed sign-in was tried on, not as the one who did it', async () => {
  const failed = (id: number, meta: Record<string, unknown>, user: Partial<AuditEntry> = {}) => entry(id, 'user.login_failed', { meta, ...user })
  const rows = await rowsOf(failed(1, { attempts: 12 }, { user_id: 7, username: 'carl' }), failed(2, { unknown_name: true }), failed(3, { more_addresses: true }), failed(4, { attempts: 2 }))
  expect(rows.map(([by]) => by)).toEqual(['Somebody, as carl (user 7)', 'Unknown name', 'Many addresses', 'Somebody, as a deleted user'])
  expect(screen.getByText('attempts: 12')).toBeInTheDocument()
})

it('says who did what to whom, also when one of them is gone', async () => {
  const carla = { target_type: 'user', target_id: '3', target_name: 'carla' }
  const rows = await rowsOf(
    entry(1, 'admin.password_reset', { user_id: 1, username: 'ada', ...carla }),
    entry(2, 'admin.password_reset', { ...carla, meta: { command_line: true } }),
    entry(3, 'admin.invite_revoke', { target_type: 'invite', target_id: '4' }),
    entry(4, 'user.delete', { ...carla, meta: { username: 'carla' } }),
    entry(5, 'user.delete', { target_type: 'user', target_id: '5' }),
  )
  expect(rows).toEqual([
    ['ada (user 1)', 'carla (user 3)'],
    ['Command line', 'carla (user 3)'],
    ['Deleted user', 'invite 4'],
    ['carla (user 3)', 'carla (user 3)'],
    ['User 5', 'User 5'],
  ])
})
