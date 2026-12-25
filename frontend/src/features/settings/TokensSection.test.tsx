import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockReply } from '../trade/testing'
import { TokensSection } from './TokensSection'

afterEach(() => vi.unstubAllGlobals())

it('says while creating a token that whatever places orders needs the scope Trade', async () => {
  mockApi((call) => (call.path === '/auth/tokens' ? { body: [] } : undefined))
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  await userEvent.click((await screen.findAllByRole('button', { name: /create token/i }))[0]!)
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/need Trade in addition to Quant or AI/)).toBeInTheDocument()
})

const token = (id: number, expires_at: string | null) => ({ id, name: `token ${id}`, prefix: `sqt_${id}`, scopes: ['read'], created_at: '2026-12-01T10:00:00Z', last_used_at: null, expires_at })
const inDays = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString()

it('marks tokens that end within a week', async () => {
  mockApi((call) => (call.path === '/auth/tokens' ? { body: [token(1, inDays(6)), token(2, inDays(8)), token(3, null), token(4, inDays(-1))] } : undefined))
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  const row = async (id: number) => (await screen.findByText(`token ${id}`)).closest('tr') as HTMLElement
  expect(within(await row(1)).getByText('Ends soon')).toBeInTheDocument()
  expect(within(await row(2)).queryByText('Ends soon')).not.toBeInTheDocument()
  expect(within(await row(3)).queryByText('Ends soon')).not.toBeInTheDocument()
  expect(within(await row(4)).getByText('Ended')).toBeInTheDocument()
})

it('asks for the password, says why, and lets a new token end after 90 days', async () => {
  let wrong = true
  const calls = mockApi((call) => {
    if (call.method === 'GET') return { body: [] }
    if (wrong) return apiError(401, 'invalid_credentials', 'The user name or password is not correct.')
    return { status: 201, body: { ...token(5, inDays(90)), token: 'sqt_secret' } }
  })
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  await userEvent.click((await screen.findAllByRole('button', { name: /create token/i }))[0]!)
  const dialog = await screen.findByRole('dialog')
  const submit = within(dialog).getByRole('button', { name: 'Create token' })
  await userEvent.type(within(dialog).getByLabelText(/^Name/), 'backup script')
  await userEvent.click(submit)
  expect(within(dialog).getByText('Enter your password to create a token.')).toBeInTheDocument()
  expect(within(dialog).getByText(/works without your password/)).toBeInTheDocument()
  const password = within(dialog).getByLabelText(/Your password/)
  expect(password).toHaveFocus()
  await userEvent.type(password, 'wrong')
  await userEvent.click(submit)
  expect(await within(dialog).findByText('That is not your password.')).toBeInTheDocument()
  expect(password).toHaveFocus()
  wrong = false
  await userEvent.clear(password)
  await userEvent.type(password, 'my-own-password')
  await userEvent.click(submit)
  expect(await screen.findByRole('dialog', { name: 'Copy your new token' })).toHaveTextContent('sqt_secret')
  expect(screen.queryByText(/You had closed the dialog/)).not.toBeInTheDocument()
  // The second click of a double click on "Create token" does not close what is shown only once.
  await userEvent.click(screen.getByRole('button', { name: 'I have copied it' }))
  expect(screen.getByRole('dialog', { name: 'Copy your new token' })).toHaveTextContent('sqt_secret')
  expect(calls.filter((call) => call.method === 'POST').at(-1)?.body).toEqual({ name: 'backup script', scopes: ['read'], expires_in_days: 90, current_password: 'my-own-password' })
})

it('says so when a token was created after the dialog had been closed', async () => {
  let answer: (reply: MockReply) => void = () => {}
  mockApi((call) => (call.method === 'POST' ? new Promise<MockReply>((resolve) => { answer = resolve }) : { body: [] }))
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  await userEvent.click((await screen.findAllByRole('button', { name: /create token/i }))[0]!)
  const dialog = await screen.findByRole('dialog')
  await userEvent.type(within(dialog).getByLabelText(/^Name/), 'backup script')
  await userEvent.type(within(dialog).getByLabelText(/Your password/), 'my-own-password')
  await userEvent.click(within(dialog).getByRole('button', { name: 'Create token' }))
  await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  answer({ status: 201, body: { ...token(5, inDays(90)), name: 'backup script', token: 'sqt_secret' } })
  expect(await screen.findByText('The token “backup script” was created')).toBeInTheDocument()
  expect(screen.queryByText(/sqt_secret/)).not.toBeInTheDocument()
})

it('takes the user to the first field that has to be filled in', async () => {
  mockApi((call) => (call.path === '/auth/tokens' ? { body: [] } : undefined))
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  await userEvent.click((await screen.findAllByRole('button', { name: /create token/i }))[0]!)
  const dialog = await screen.findByRole('dialog')
  await userEvent.click(within(dialog).getByRole('button', { name: 'Create token' }))
  expect(within(dialog).getByText('Give the token a name so you can recognize it later.')).toBeInTheDocument()
  expect(within(dialog).getByLabelText(/^Name/)).toHaveFocus()
})

it('keeps the keyboard in the list when a token is revoked, and says below its name when it was used', async () => {
  let revoked = false
  mockApi((call) => {
    if (call.method === 'DELETE') revoked = true
    return { body: [token(1, null), token(2, null), { ...token(3, null), last_used_at: inDays(-2) }].filter((row) => !(revoked && row.id === 2)) }
  })
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  const user = userEvent.setup()
  // On a phone the column "Last used" gives its room to the menu of the row.
  expect((await screen.findByText('token 1')).closest('td')).toHaveTextContent('Never used')
  expect(screen.getByText('token 3').closest('td')).toHaveTextContent('Used 2 days ago')
  screen.getByRole('button', { name: 'Actions: token 2' }).focus()
  await user.keyboard('{Enter}')
  await screen.findByRole('menuitem', { name: 'Revoke token' })
  await user.keyboard('{Enter}')
  ;(await screen.findByRole('button', { name: 'Revoke token' })).focus()
  await user.keyboard('{Enter}')
  await waitFor(() => expect(screen.queryByText('token 2')).not.toBeInTheDocument())
  expect(screen.getByRole('button', { name: 'Actions: token 3' })).toHaveFocus()
})

it('leads to the list when nobody knows whether the token was created', async () => {
  mockApi((call) => (call.method === 'POST' ? Promise.reject(new TypeError('Failed to fetch')) : { body: [] }))
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  await userEvent.click((await screen.findAllByRole('button', { name: /create token/i }))[0]!)
  const dialog = await screen.findByRole('dialog')
  await userEvent.type(within(dialog).getByLabelText(/^Name/), 'backup script')
  await userEvent.type(within(dialog).getByLabelText(/Your password/), 'my-own-password')
  await userEvent.click(within(dialog).getByRole('button', { name: 'Create token' }))
  expect(await within(dialog).findByText('No answer from the server. The token may have been created, and it cannot be shown any more. Look at the list and revoke it before you create another.')).toBeVisible()
})
