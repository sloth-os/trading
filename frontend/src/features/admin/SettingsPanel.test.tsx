import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { createTestQueryClient, makeUser, renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockReply } from '../trade/testing'
import { adminKeys, type RuntimeSettings } from './api'
import { SettingsPanel } from './SettingsPanel'

afterEach(() => vi.unstubAllGlobals())

const CONFIGURED: RuntimeSettings['configured'] = {
  registration_mode: 'open', demo_llm_enabled: true, default_starting_cash: '100000',
  max_accounts_per_user: 10, max_worlds_per_user: 5, max_agents_per_user: 5, max_deployments_per_user: 10, max_strategies_per_user: 200,
  max_concurrent_jobs_per_user: 2, max_open_orders_per_account: 200, llm_default_daily_token_limit: 300000, llm_max_concurrency_per_user: 2,
}

/** A server that keeps what is saved; `refuse` answers a save instead. */
async function open(changed: Partial<RuntimeSettings['configured']> = {}) {
  const server = { settings: { ...CONFIGURED, ...changed }, refuse: undefined as MockReply }
  const answer = () => ({ body: { ...server.settings, configured: CONFIGURED, overridden: Object.entries(server.settings).flatMap(([key, value]) => (value === CONFIGURED[key as keyof typeof CONFIGURED] ? [] : [key])) } })
  const calls = mockApi((call) => {
    if (call.path !== '/admin/settings') return undefined
    if (call.method === 'PATCH') {
      if (server.refuse) return server.refuse
      server.settings = { ...server.settings, ...(call.body as object) }
    }
    return answer()
  })
  const queryClient = createTestQueryClient()
  renderRoutes([{ path: '/', element: <SettingsPanel /> }], { queryClient, session: { user: makeUser({ role: 'admin' }) } })
  await screen.findByRole('button', { name: 'Save settings' })
  const saved = () => calls.filter((call) => call.method === 'PATCH').map((call) => call.body)
  return { server, saved, user: userEvent.setup(), refresh: () => act(() => queryClient.invalidateQueries({ queryKey: adminKeys.scope('settings') })) }
}

const field = (label: RegExp) => screen.getByLabelText(label)
const save = () => screen.getByRole('button', { name: 'Save settings' })

it('keeps what was typed when somebody else saves another setting meanwhile', async () => {
  const { server, saved, user, refresh } = await open()
  await user.click(screen.getByRole('radio', { name: /By invitation/ }))
  await user.clear(field(/^Simulated accounts/))
  await user.type(field(/^Simulated accounts/), '20')
  await user.clear(field(/^Starting cash/))
  await user.type(field(/^Starting cash/), '250000')
  server.settings = { ...server.settings, max_agents_per_user: 7 }
  await refresh()
  await waitFor(() => expect(field(/^Trading agents/)).toHaveValue('7'))
  expect(field(/^Simulated accounts/)).toHaveValue('20')
  expect(field(/^Starting cash/)).toHaveValue('250000')
  expect(screen.getByRole('radio', { name: /By invitation/ })).toBeChecked()
  await user.click(save())
  await waitFor(() => expect(saved()).toEqual([{ registration_mode: 'invite', max_accounts_per_user: 20, default_starting_cash: '250000' }]))
  // What is saved is no longer typed text: the form follows the server again.
  await screen.findByText('Server settings saved')
  server.settings = { ...server.settings, max_accounts_per_user: 30 }
  await refresh()
  await waitFor(() => expect(field(/^Simulated accounts/)).toHaveValue('30'))
})

it('goes to the field that was refused, by the form or by the server', async () => {
  const { server, saved, user } = await open()
  await user.clear(field(/^Simulated accounts/))
  await user.type(field(/^Simulated accounts/), '2000')
  await user.click(save())
  expect(screen.getByText('Enter a whole number from 1 to 1,000.')).toBeInTheDocument()
  expect(field(/^Simulated accounts/)).toHaveFocus()
  expect(saved()).toEqual([])

  server.refuse = apiError(422, 'validation_failed', 'Some values are not valid.', { fields: [{ field: 'body.max_worlds_per_user', message: 'Too many for this server.' }] })
  await user.clear(field(/^Simulated accounts/))
  await user.type(field(/^Simulated accounts/), '20')
  await user.click(save())
  expect(await screen.findByText('Too many for this server.')).toBeInTheDocument()
  expect(field(/^Replay worlds/)).toHaveFocus()
})

it('leaves the keyboard on the buttons that saved or discarded', async () => {
  const { saved, user } = await open()
  await user.clear(field(/^Starting cash/))
  await user.type(field(/^Starting cash/), '5000')
  save().focus()
  await user.keyboard('{Enter}')
  await screen.findByText('Server settings saved')
  await waitFor(() => expect(save()).toHaveAttribute('aria-disabled', 'true'))
  expect(save()).toHaveFocus()
  await user.keyboard('{Enter}')
  await user.type(field(/^Starting cash/), '0')
  const discard = screen.getByRole('button', { name: 'Discard changes' })
  discard.focus()
  await user.keyboard('{Enter}')
  expect(field(/^Starting cash/)).toHaveValue('5000')
  expect(discard).toHaveFocus()
  expect(saved()).toHaveLength(1)
})

it('names the installation default beside a changed value, and no change where the values are the same', async () => {
  const { user } = await open({ registration_mode: 'closed', max_accounts_per_user: 12, default_starting_cash: '250000.50', demo_llm_enabled: false })
  for (const value of ['Open', '10', '100,000', 'on']) expect(screen.getByText(`Changed from the installation default (${value})`)).toBeInTheDocument()
  await user.clear(field(/^Starting cash/))
  await user.type(field(/^Starting cash/), '250000.5')
  expect(save()).toHaveAttribute('aria-disabled', 'true')
})

it('says that 0 means no limit on the shared model, also before registration is opened', async () => {
  const { saved, user } = await open({ registration_mode: 'invite' })
  const allowance = field(/^Daily token allowance/)
  expect(allowance).toHaveAccessibleDescription(/0 means no limit/)
  await user.clear(allowance)
  await user.type(allowance, '0')
  await user.click(screen.getByRole('radio', { name: /^Open/ }))
  await user.click(save())
  const question = await screen.findByRole('alertdialog')
  expect(question).toHaveTextContent('use the shared model providers without a limit.')
  await user.click(within(question).getByRole('button', { name: 'Open registration' }))
  await waitFor(() => expect(saved()).toEqual([{ registration_mode: 'open', llm_default_daily_token_limit: 0 }]))
})
