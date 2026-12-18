import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { AdminUser, RuntimeSettings } from './api'
import { changedSettings, toFormValues, validateSettings } from './settingsForm'
import { UsersPanel } from './UsersPanel'

afterEach(() => vi.unstubAllGlobals())

function makeAdminUser(overrides: Partial<AdminUser> = {}): AdminUser {
  return { id: 2, username: 'bob', display_name: 'Bob', email: 'bob@example.test', role: 'user', status: 'active', llm_daily_token_limit: null, locked_until: null, created_at: '2026-12-01T10:00:00Z', last_login_at: null, ...overrides } as AdminUser
}

const ME = makeAdminUser({ id: 1, username: 'alice', display_name: 'Alice', role: 'admin' })

function renderPanel(handler: (call: MockCall) => MockReply) {
  const calls = mockApi(handler)
  renderRoutes([{ path: '/', element: <UsersPanel defaultLimit={200000} /> }], { session: { user: makeUser({ id: 1, username: 'alice', role: 'admin' }) } })
  return calls
}

const rowOf = async (name: string) => (await screen.findByText(name)).closest('tr') as HTMLElement

describe('admin user table', () => {
  it('lists users with role, status and allowance', async () => {
    renderPanel((call) => (call.path === '/admin/users' ? { body: { items: [ME, makeAdminUser({ status: 'disabled', llm_daily_token_limit: 50000 })], next_cursor: null } } : undefined))
    const alice = await rowOf('alice')
    expect(within(alice).getByText('You')).toBeInTheDocument()
    expect(within(alice).getByText('Administrator')).toBeInTheDocument()
    expect(within(alice).getByText('Default')).toBeInTheDocument()
    const bob = await rowOf('bob')
    expect(within(bob).getByText('Disabled')).toBeInTheDocument()
    expect(within(bob).getByText('Never')).toBeInTheDocument()
  })

  it('does not let administrators change their own role or disable themselves', async () => {
    renderPanel((call) => (call.path === '/admin/users' ? { body: { items: [ME], next_cursor: null } } : undefined))
    const alice = await rowOf('alice')
    await userEvent.click(within(alice).getByRole('button'))
    expect(await screen.findByRole('menuitem', { name: 'Remove administrator rights' })).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('menuitem', { name: 'Disable' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('asks before making a user an administrator, then sends the change', async () => {
    const calls = renderPanel((call) => {
      if (call.method === 'GET' && call.path === '/admin/users') return { body: { items: [ME, makeAdminUser()], next_cursor: null } }
      if (call.method === 'PATCH' && call.path === '/admin/users/2') return { body: makeAdminUser({ role: 'admin' }) }
      return undefined
    })
    const bob = await rowOf('bob')
    await userEvent.click(within(bob).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Make administrator' }))
    expect(calls.some((call) => call.method === 'PATCH')).toBe(false)
    const dialog = await screen.findByRole('alertdialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Make administrator' }))
    await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ role: 'admin' }))
  })

  it('clears a user allowance with null and rejects a negative one', async () => {
    const calls = renderPanel((call) => {
      if (call.method === 'GET' && call.path === '/admin/users') return { body: { items: [makeAdminUser({ llm_daily_token_limit: 50000 })], next_cursor: null } }
      if (call.method === 'PATCH') return { body: makeAdminUser() }
      return undefined
    })
    const bob = await rowOf('bob')
    await userEvent.click(within(bob).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Set daily token allowance' }))
    const field = await screen.findByLabelText('Tokens per day')
    expect(field).toHaveValue('50000')
    await userEvent.clear(field)
    await userEvent.type(field, '-5')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/Enter a whole number of tokens/)).toBeInTheDocument()
    await userEvent.clear(field)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ llm_daily_token_limit: null }))
  })

  it('searches on the server and shows the error state when the list fails', async () => {
    const calls = renderPanel((call) => (call.query.get('q') === 'zed' ? apiError(500, 'server_error', 'The database is busy') : { body: { items: [ME], next_cursor: null } }))
    await rowOf('alice')
    await userEvent.type(screen.getByLabelText('Search users'), 'zed')
    await waitFor(() => expect(calls.some((call) => call.query.get('q') === 'zed')).toBe(true))
    expect(await screen.findByText(/The database is busy/)).toBeInTheDocument()
  })
})

describe('server settings form', () => {
  const saved: RuntimeSettings = {
    registration_mode: 'invite', demo_llm_enabled: true, default_starting_cash: '100000.00', overridden: [],
    max_accounts_per_user: 10, max_worlds_per_user: 5, max_agents_per_user: 5, max_deployments_per_user: 10, max_strategies_per_user: 200,
    max_concurrent_jobs_per_user: 2, max_open_orders_per_account: 200, llm_default_daily_token_limit: 200000, llm_max_concurrency_per_user: 2,
  }

  it('sends only what changed, with money kept as text', () => {
    const values = toFormValues(saved)
    expect(changedSettings(values, saved)).toEqual({})
    values.registration_mode = 'closed'
    values.default_starting_cash = '250000.50'
    values.limits.max_agents_per_user = '0'
    expect(validateSettings(values)).toEqual({})
    expect(changedSettings(values, saved)).toEqual({ registration_mode: 'closed', default_starting_cash: '250000.50', max_agents_per_user: 0 })
  })

  it('rejects values outside the server bounds', () => {
    const values = toFormValues(saved)
    values.default_starting_cash = '0'
    values.limits.max_concurrent_jobs_per_user = '65'
    values.limits.max_accounts_per_user = '1.5'
    expect(Object.keys(validateSettings(values)).sort()).toEqual(['default_starting_cash', 'max_accounts_per_user', 'max_concurrent_jobs_per_user'])
  })
})
