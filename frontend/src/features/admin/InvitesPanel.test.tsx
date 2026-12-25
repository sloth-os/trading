import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi, type MockReply } from '../trade/testing'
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
  // The code cannot be asked for again: a stray key does not close its dialog.
  await user.keyboard('{Escape}')
  expect(screen.getByDisplayValue('code-of-the-class')).toBeInTheDocument()
  expect(screen.queryByText('An invitation was created')).not.toBeInTheDocument()
  expect(calls.find((call) => call.method === 'POST')?.body).toEqual({ note: '', expires_in_hours: 168, max_uses: 30 })
})

it('does not lose the code to the second click on "Create invitation"', async () => {
  mockApi((call) => (call.method === 'POST' ? { status: 201, body: { ...invite({ id: 2 }), code: 'code-of-the-class' } } : { body: { items: [], next_cursor: null } }))
  renderRoutes([{ path: '/', element: <InvitesPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  const user = userEvent.setup()
  await user.click((await screen.findAllByRole('button', { name: 'New invitation' }))[0] as HTMLElement)
  await user.click(await screen.findByRole('button', { name: 'Create invitation' }))
  // "Done" comes up in the same place.
  await user.click(await screen.findByRole('button', { name: 'Done' }))
  expect(screen.getByDisplayValue('code-of-the-class')).toBeInTheDocument()
  await waitFor(() => expect(screen.getByRole('button', { name: 'Done' })).toBeEnabled())
  await user.click(screen.getByRole('button', { name: 'Done' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
})

it('keeps the keyboard at its place in the list when an invitation is revoked', async () => {
  let revoked = false
  mockApi((call) => {
    if (call.method === 'DELETE') revoked = true
    return { body: { items: [invite({ id: 3, note: 'first', uses: 0 }), invite({ id: 2, note: 'second', uses: 0, state: revoked ? 'revoked' : 'active' }), invite({ id: 1, note: 'third', uses: 0 })], next_cursor: null } }
  })
  renderRoutes([{ path: '/', element: <InvitesPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  const user = userEvent.setup()
  ;(await screen.findByRole('button', { name: 'Actions: second' })).focus()
  await user.keyboard('{Enter}')
  await screen.findByRole('menuitem', { name: 'Revoke' })
  await user.keyboard('{Enter}')
  ;(await screen.findByRole('button', { name: 'Revoke invitation' })).focus()
  await user.keyboard('{Enter}')
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Actions: second' })).not.toBeInTheDocument())
  expect(screen.getByRole('button', { name: 'Actions: third' })).toHaveFocus()
})

it('says so when an invitation was created after its dialog had been closed', async () => {
  let answer: (reply: MockReply) => void = () => {}
  mockApi((call) => (call.method === 'POST' ? new Promise<MockReply>((resolve) => { answer = resolve }) : { body: { items: [], next_cursor: null } }))
  renderRoutes([{ path: '/', element: <InvitesPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  const user = userEvent.setup()
  await user.click((await screen.findAllByRole('button', { name: 'New invitation' }))[0] as HTMLElement)
  await user.click(await screen.findByRole('button', { name: 'Create invitation' }))
  await user.click(screen.getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  answer({ status: 201, body: { ...invite({ id: 2 }), code: 'nobody-saw-it' } })
  expect(await screen.findByText('An invitation was created')).toBeInTheDocument()
  expect(screen.queryByText(/nobody-saw-it/)).not.toBeInTheDocument()
})

it('leads to the list when nobody knows whether the invitation was created', async () => {
  mockApi((call) => (call.method === 'POST' ? Promise.reject(new TypeError('Failed to fetch')) : { body: { items: [], next_cursor: null } }))
  renderRoutes([{ path: '/', element: <InvitesPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  const user = userEvent.setup()
  await user.click((await screen.findAllByRole('button', { name: 'New invitation' }))[0] as HTMLElement)
  await user.click(await screen.findByRole('button', { name: 'Create invitation' }))
  expect(await screen.findByText('The invitation may have been created, and its code cannot be shown any more. Look at the list and revoke it before you create another.')).toBeVisible()
})
