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
  return { id: 2, username: 'bob', display_name: 'Bob', email: 'bob@example.test', role: 'user', status: 'active', llm_daily_token_limit: null, locked_until: null, created_at: '2026-12-01T10:00:00Z', last_login_at: null, must_change_password: false, temporary_password_expires_at: null, ...overrides } as AdminUser
}

const ME = makeAdminUser({ id: 1, username: 'alice', display_name: 'Alice', role: 'admin' })

function renderPanel(handler: (call: MockCall) => MockReply, defaultLimit = 200000) {
  const calls = mockApi(handler)
  renderRoutes([{ path: '/', element: <UsersPanel defaultLimit={defaultLimit} /> }], { session: { user: makeUser({ id: 1, username: 'alice', role: 'admin' }) } })
  return calls
}

const rowOf = async (name: string) => (await screen.findByText(name)).closest('tr') as HTMLElement

describe('admin user table', () => {
  it('lists users with role, status and allowance', async () => {
    renderPanel((call) => (call.path === '/admin/users' ? { body: { items: [ME, makeAdminUser({ status: 'disabled', llm_daily_token_limit: 50000 })], next_cursor: null } } : undefined))
    const alice = await rowOf('alice')
    expect(within(alice).getByText('You')).toBeInTheDocument()
    expect(within(alice).getAllByText('Administrator')).toHaveLength(2) // in its column, and on a phone below the name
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
    expect(screen.getByRole('menuitem', { name: 'Reset password' })).toHaveAttribute('aria-disabled', 'true')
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
    const confirmButton = within(dialog).getByRole('button', { name: 'Make administrator' })
    expect(confirmButton).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText(/Your password/), 'my-own-password')
    await userEvent.click(confirmButton)
    await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ role: 'admin', current_password: 'my-own-password' }))
    expect(await screen.findByText('bob is now an administrator')).toBeInTheDocument()
  })

  it('takes administrator rights away without asking for the password', async () => {
    const calls = renderPanel((call) => {
      if (call.method === 'GET' && call.path === '/admin/users') return { body: { items: [ME, makeAdminUser({ role: 'admin' })], next_cursor: null } }
      return call.method === 'PATCH' ? { body: makeAdminUser() } : undefined
    })
    await userEvent.click(within(await rowOf('bob')).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Remove administrator rights' }))
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove rights' }))
    await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ role: 'user' }))
  })

  it('keeps the question open when the password is wrong', async () => {
    renderPanel((call) => {
      if (call.method === 'GET') return { body: { items: [ME, makeAdminUser()], next_cursor: null } }
      return apiError(401, 'invalid_credentials', 'The user name or password is not correct.')
    })
    await userEvent.click(within(await rowOf('bob')).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Reset password' }))
    const question = await screen.findByRole('alertdialog')
    await userEvent.type(within(question).getByLabelText(/Your password/), 'not-my-password')
    await userEvent.click(within(question).getByRole('button', { name: 'Reset password' }))
    expect(await within(question).findByText('That is not your password.')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: /Temporary password/ })).not.toBeInTheDocument()
  })

  it('resets a password after a confirmation and shows the temporary one exactly once', async () => {
    let waiting = false
    const calls = renderPanel((call) => {
      if (call.method === 'GET' && call.path === '/admin/users') {
        return { body: { items: [ME, makeAdminUser(waiting ? { must_change_password: true, temporary_password_expires_at: '2999-01-04T10:00:00Z' } : {})], next_cursor: null } }
      }
      if (call.method === 'POST' && call.path === '/admin/users/2/reset-password') {
        waiting = true
        return { body: { temporary_password: 'abcde-fghjk-mnpqr-stuvw', expires_at: '2999-01-04T10:00:00Z', revoked_sessions: 2, revoked_tokens: 1, closed_streams: 1 } }
      }
      return undefined
    })
    const bob = await rowOf('bob')
    await userEvent.click(within(bob).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Reset password' }))
    const question = await screen.findByRole('alertdialog', { name: 'Reset the password of bob?' })
    expect(question).toHaveTextContent('all API tokens are revoked')
    expect(calls.some((call) => call.method === 'POST')).toBe(false)
    await userEvent.type(within(question).getByLabelText(/Your password/), 'my-own-password')
    await userEvent.click(within(question).getByRole('button', { name: 'Reset password' }))

    const dialog = await screen.findByRole('dialog', { name: 'Temporary password of bob' })
    expect(within(dialog).getByLabelText('Temporary password')).toHaveValue('abcde-fghjk-mnpqr-stuvw')
    expect(within(dialog).getByRole('button', { name: 'Copy password' })).toBeInTheDocument()
    expect(dialog).toHaveTextContent('Ended: 2 sessions and 1 API token.')
    await userEvent.keyboard('{Escape}')
    expect(dialog).toBeInTheDocument()
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Done' })).toBeEnabled())
    await userEvent.click(within(dialog).getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(document.body.innerHTML).not.toContain('abcde-fghjk')
    expect(await screen.findByText(/Temporary password until/)).toBeInTheDocument()
    expect(calls.filter((call) => call.method === 'POST').map((call) => call.body)).toEqual([{ current_password: 'my-own-password' }])
  })

  it('says that nobody can see the temporary password when the answer with it was lost', async () => {
    renderPanel((call) => {
      if (call.method === 'GET') return { body: { items: [ME, makeAdminUser()], next_cursor: null } }
      return Promise.reject(new TypeError('Failed to fetch')) as unknown as MockReply
    })
    await userEvent.click(within(await rowOf('bob')).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Reset password' }))
    const question = await screen.findByRole('alertdialog')
    await userEvent.type(within(question).getByLabelText(/Your password/), 'my-own-password')
    await userEvent.click(within(question).getByRole('button', { name: 'Reset password' }))
    expect(await within(question).findByText(/the temporary one cannot be shown any more: reset the password once more/)).toBeInTheDocument()
  })

  it.each([
    ['300,000', 300_000],
    [' 1,000,000 ', 1_000_000],
    ['007', 7],
    ['300.000', null],
    ['0x20', null],
    ['1e5', null],
    ['3,00', null],
    ['1.5', null],
  ])('reads the allowance %s as %s', async (text, limit) => {
    const calls = renderPanel((call) => ({ body: call.method === 'GET' ? { items: [makeAdminUser()], next_cursor: null } : makeAdminUser({ llm_daily_token_limit: limit }) }))
    await userEvent.click(within(await rowOf('bob')).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Set daily token allowance' }))
    await userEvent.type(await screen.findByLabelText('Tokens per day'), text)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    if (limit === null) expect(await screen.findByText(/Enter a whole number of tokens/)).toBeInTheDocument()
    else await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.filter((call) => call.method === 'PATCH').map((call) => call.body)).toEqual(limit === null ? [] : [{ llm_daily_token_limit: limit }])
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

  it.each([
    [200000, 'Empty uses the server default (200,000). 0 blocks shared providers for this user.'],
    [0, 'Empty uses the server default (no limit). 0 blocks shared providers for this user.'],
  ])('keeps a user off the shared providers with 0, whatever the default of the server is: %s', async (defaultLimit, hint) => {
    let limit: number | null = null
    const calls = renderPanel((call) => {
      if (call.method === 'PATCH') limit = (call.body as { llm_daily_token_limit: number }).llm_daily_token_limit
      const bob = makeAdminUser({ llm_daily_token_limit: limit })
      return { body: call.method === 'GET' ? { items: [bob], next_cursor: null } : bob }
    }, defaultLimit)
    const bob = await rowOf('bob')
    expect(within(bob).getByText('Default')).toBeInTheDocument()
    await userEvent.click(within(bob).getByRole('button'))
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Set daily token allowance' }))
    const field = await screen.findByLabelText('Tokens per day')
    expect(field).toHaveAccessibleDescription(hint)
    await userEvent.type(field, '0')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ llm_daily_token_limit: 0 }))
    expect(await within(await rowOf('bob')).findByText('None')).toBeInTheDocument()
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
  const configured: RuntimeSettings['configured'] = {
    registration_mode: 'invite', demo_llm_enabled: true, default_starting_cash: '100000.00',
    max_accounts_per_user: 10, max_worlds_per_user: 5, max_agents_per_user: 5, max_deployments_per_user: 10, max_strategies_per_user: 200,
    max_concurrent_jobs_per_user: 2, max_open_orders_per_account: 200, llm_default_daily_token_limit: 200000, llm_max_concurrency_per_user: 2,
  }
  const saved: RuntimeSettings = { ...configured, configured, overridden: [] }

  it('sends only what changed, with money kept as text', () => {
    const values = toFormValues(saved)
    expect(changedSettings(values, saved)).toEqual({})
    values.registration_mode = 'closed'
    values.default_starting_cash = '250000.50'
    values.limits.max_agents_per_user = '0'
    values.limits.llm_default_daily_token_limit = '1,500,000'
    values.limits.max_strategies_per_user = ' 200 '
    expect(validateSettings(values)).toEqual({})
    expect(changedSettings(values, saved)).toEqual({ registration_mode: 'closed', default_starting_cash: '250000.50', max_agents_per_user: 0, llm_default_daily_token_limit: 1_500_000 })
  })

  it('rejects values outside the server bounds', () => {
    const values = toFormValues(saved)
    values.default_starting_cash = '0'
    values.limits.max_concurrent_jobs_per_user = '65'
    values.limits.max_accounts_per_user = '1.5'
    expect(Object.keys(validateSettings(values)).sort()).toEqual(['default_starting_cash', 'max_accounts_per_user', 'max_concurrent_jobs_per_user'])
  })
})
