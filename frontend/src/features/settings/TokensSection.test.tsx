import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { apiError, mockApi } from '../trade/testing'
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
  await userEvent.type(password, 'wrong')
  await userEvent.click(submit)
  expect(await within(dialog).findByText('That is not your password.')).toBeInTheDocument()
  wrong = false
  await userEvent.clear(password)
  await userEvent.type(password, 'my-own-password')
  await userEvent.click(submit)
  expect(await screen.findByRole('dialog', { name: 'Copy your new token' })).toHaveTextContent('sqt_secret')
  expect(calls.filter((call) => call.method === 'POST').at(-1)?.body).toEqual({ name: 'backup script', scopes: ['read'], expires_in_days: 90, current_password: 'my-own-password' })
})
