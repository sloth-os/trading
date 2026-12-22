import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import type { Invite, InviteUse } from './api'
import { InvitesPanel } from './InvitesPanel'

afterEach(() => vi.unstubAllGlobals())

const invite = (overrides: Partial<Invite>): Invite => ({ id: 1, note: 'class 9b', max_uses: 30, uses: 3, created_at: '2026-12-01T09:00:00Z', expires_at: '2027-01-01T09:00:00Z', revoked_at: null, state: 'active', ...overrides })
const use = (user_id: number, username: string): InviteUse => ({ user_id, username, display_name: username, created_at: '2026-12-02T09:00:00Z' })

it('makes one code for a class and shows who used it', async () => {
  const calls = mockApi((call) => {
    if (call.path === '/admin/invites' && call.method === 'POST') return { status: 201, body: { ...invite({ id: 2, note: '', uses: 0 }), code: 'code-of-the-class' } }
    if (call.path === '/admin/invites') return { body: { items: [invite({}), invite({ id: 3, note: 'nobody yet', uses: 0 })], next_cursor: null } }
    if (call.path === '/admin/invites/1/uses') return { body: { items: [use(8, 'ben'), use(7, 'ada')], next_cursor: null } }
    return undefined
  })
  renderRoutes([{ path: '/', element: <InvitesPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  const user = userEvent.setup()

  const row = (await screen.findByText('class 9b')).closest('tr') as HTMLElement
  expect(row).toHaveTextContent('3 of 30')
  await user.click(within(row).getByRole('button', { name: /class 9b/ }))
  await user.click(await screen.findByRole('menuitem', { name: 'Who used it' }))
  const list = await screen.findByRole('dialog', { name: 'Who used this invitation' })
  expect(await within(list).findAllByText('ada')).not.toHaveLength(0)
  expect(list).toHaveTextContent('3 of 30 accounts made')
  expect(list).toHaveTextContent('One account is not in the list')
  await user.click(within(list).getAllByRole('button', { name: 'Close' })[0] as HTMLElement)

  await user.click(screen.getByRole('button', { name: 'New invitation' }))
  const form = await screen.findByRole('dialog', { name: 'New invitation' })
  const count = within(form).getByLabelText(/For how many accounts/)
  expect(count).toHaveValue('1')
  await user.clear(count)
  expect(form).toHaveTextContent('Enter a whole number from 1 to 500.')
  expect(within(form).getByRole('button', { name: 'Create invitation' })).toBeDisabled()
  await user.type(count, '30')
  await user.click(within(form).getByRole('button', { name: 'Create invitation' }))
  expect(await screen.findByDisplayValue('code-of-the-class')).toBeInTheDocument()
  expect(screen.getByRole('dialog')).toHaveTextContent('30 accounts can be made with it')
  expect(calls.find((call) => call.method === 'POST')?.body).toEqual({ note: '', expires_in_hours: 168, max_uses: 30 })
})
