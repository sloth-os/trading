import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { apiError, makeAccount, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { AccountDetail } from '../trade/types'
import { AccountsPage } from './AccountsPage'

afterEach(() => vi.unstubAllGlobals())

const LIVE = makeWorld({ id: 1, kind: 'live', name: 'Live market' })

function server(account: AccountDetail = makeAccount(), extra?: (call: MockCall) => MockReply | Promise<MockReply>) {
  return mockApi(async (call) => {
    const reply = await extra?.(call)
    if (reply) return reply
    if (call.path === '/meta') return { body: { data_mode: 'synthetic', features: {}, default_starting_cash: '250000' } }
    if (call.path === '/worlds') return { body: { items: [LIVE, makeWorld()], next_cursor: null } }
    if (call.path === '/accounts' && call.method === 'GET') return { body: { items: [{ ...account }], next_cursor: null } }
    if (call.path.startsWith('/accounts') && call.method !== 'GET') return { body: account }
    return undefined
  })
}

const openPage = () => renderRoutes([{ path: '/', element: <AccountsPage /> }])
type User = ReturnType<typeof userEvent.setup>

async function openDialog(user: User, item: 'New account' | 'Settings and rules' | 'Deposit or withdraw' | 'Reset') {
  if (item === 'New account') await user.click(await screen.findByRole('button', { name: item }))
  else {
    await user.click(await screen.findByRole('button', { name: /^Actions\b.*Practice/ }))
    await user.click(await screen.findByRole('menuitem', { name: item }))
  }
  return within(await screen.findByRole('dialog'))
}

async function retype(user: User, field: HTMLElement, text: string) {
  await user.clear(field)
  if (text) await user.type(field, text)
}

describe('the starting cash', () => {
  it('that an empty field gives is that of the installation', async () => {
    server()
    openPage()
    const dialog = await openDialog(userEvent.setup(), 'New account')
    expect(await dialog.findByText(/Leave empty to start with \$250,000\.00/)).toBeInTheDocument()
    expect(dialog.getByLabelText(/^Starting cash/)).toHaveAttribute('placeholder', '250000.00')
  })

  it('names no amount while that of the installation is not known', async () => {
    server(undefined, (call) => (call.path === '/meta' ? apiError(503, 'service_unavailable', 'Not now.') : undefined))
    openPage()
    const dialog = await openDialog(userEvent.setup(), 'New account')
    expect(dialog.getByText("Leave empty for the installation's default.")).toBeInTheDocument()
    expect(dialog.getByLabelText(/^Starting cash/)).not.toHaveAttribute('placeholder')
  })

  it.each(['New account', 'Reset'] as const)('is checked beside its field before anything is sent (%s)', async (item) => {
    const calls = server()
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, item)
    if (item === 'New account') await user.type(dialog.getByLabelText(/^Name/), 'Course')
    const submit = dialog.getByRole('button', { name: item === 'New account' ? 'Create account' : 'Reset account' })
    const cash = dialog.getByLabelText(/^Starting cash/)
    for (const wrong of ['0', '0.99', '1000000000.01']) {
      await retype(user, cash, wrong)
      expect(cash).toHaveAccessibleDescription(/Between \$1 and \$1 billion\./)
      expect(submit).toBeDisabled()
    }
    await retype(user, cash, '1000000000')
    expect(cash).not.toHaveAccessibleDescription(/Between \$1/)
    await user.click(submit)
    await waitFor(() => expect(calls.find((call) => call.method === 'POST')?.body).toMatchObject({ starting_cash: '1000000000' }))
  })
})

describe('the rules of an account', () => {
  const SETTINGS = {
    commission: { kind: 'per_share', rate: '0.005', minimum: '1', max_pct: '0.01' },
    slippage_bps: '1',
    crypto_slippage_bps: '9',
    spread_bps: '0',
    allow_fractional: true,
    allow_short: true,
    initial_margin: '0.5',
    maintenance_long: '0.25',
    maintenance_short: '0.3',
    margin_rate_apr: '0.08',
    borrow_rate_apr: '0.01',
    liquidity_guard: false,
    limit_fill: 'touch',
    max_participation: '0.05',
    max_open_orders: 20,
  }
  const changed = (calls: MockCall[]) => calls.filter((call) => call.method === 'PATCH').map((call) => call.body)

  it('stay as they are where nothing was changed, those that the form does not offer included', async () => {
    const calls = server(makeAccount({ kind: 'margin', settings: SETTINGS }))
    openPage()
    const user = userEvent.setup()
    let dialog = await openDialog(user, 'Settings and rules')
    await retype(user, dialog.getByLabelText(/^Name/), 'Renamed')
    await user.click(dialog.getByRole('button', { name: 'Save settings' }))
    await waitFor(() => expect(changed(calls)).toEqual([{ name: 'Renamed' }]))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    dialog = await openDialog(user, 'Settings and rules')
    await retype(user, dialog.getByLabelText('Commission per share'), '0.0035')
    await retype(user, dialog.getByLabelText('Slippage'), '2')
    await user.click(dialog.getByRole('button', { name: 'Save settings' }))
    await waitFor(() => expect(changed(calls)).toHaveLength(2))
    expect(changed(calls)[1]).toEqual({ name: 'Practice', settings: { commission: { kind: 'per_share', rate: '0.0035', minimum: '1', max_pct: '0.01' }, slippage_bps: '2' } })
  })

  it.each([
    { label: 'Commission per share', wrong: ['', '1001'], reason: 'Enter a number between 0 and 1,000.' },
    { label: 'Minimum commission per order', wrong: [''], reason: 'Enter a number between 0 and 1,000.' },
    { label: 'Slippage', wrong: ['', '501'], reason: 'Enter a number between 0 and 500.' },
    { label: 'Spread', wrong: [''], reason: 'Enter a number between 0 and 500.' },
    { label: 'Initial margin', wrong: ['', '9'], reason: 'Enter a number between 10 and 100.' },
    { label: 'Maintenance margin, long', wrong: ['', '4'], reason: 'Enter a number between 5 and 100.' },
    { label: 'Maintenance margin, long', wrong: ['50.01'], reason: 'At most the initial margin.' },
    { label: 'Maintenance margin, short', wrong: [''], reason: 'Enter a number between 5 and 100.' },
    { label: 'Margin interest per year', wrong: [''], reason: 'Enter a number between 0 and 100.' },
    { label: 'Borrow fee per year', wrong: ['', '101'], reason: 'Enter a number between 0 and 100.' },
  ])('are not saved with a value that is missing or not possible ($label, $reason)', async ({ label, wrong, reason }) => {
    const calls = server(makeAccount({ kind: 'margin', settings: SETTINGS }))
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'Settings and rules')
    const field = dialog.getByLabelText(label)
    const before = (field as HTMLInputElement).value
    const save = dialog.getByRole('button', { name: 'Save settings' })
    for (const value of wrong) {
      await retype(user, field, value)
      expect(dialog.getByText(reason)).toBeInTheDocument()
      expect(field).toHaveAccessibleDescription(new RegExp(reason.replaceAll('.', '\\.')))
      expect(save).toBeDisabled()
    }
    await retype(user, field, before)
    expect(save).toBeEnabled()
    expect(changed(calls)).toEqual([])
  })

  it('offer a minimum commission only where it has an effect', async () => {
    server(makeAccount({ settings: { ...SETTINGS, commission: { kind: 'flat', rate: '1', minimum: '2', max_pct: null } } }))
    openPage()
    const dialog = await openDialog(userEvent.setup(), 'Settings and rules')
    expect(dialog.getByLabelText('Fee per order')).toHaveValue('1')
    expect(dialog.queryByLabelText('Minimum commission per order')).not.toBeInTheDocument()
  })

  it('send nothing of a minimum commission that is not asked for with a flat fee', async () => {
    const calls = server(makeAccount({ kind: 'margin', settings: SETTINGS }))
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'Settings and rules')
    await retype(user, dialog.getByLabelText('Minimum commission per order'), '5000')
    await user.selectOptions(dialog.getByLabelText('Commission'), 'Flat fee per order')
    await user.click(dialog.getByRole('button', { name: 'Save settings' }))
    await waitFor(() => expect(changed(calls)).toHaveLength(1))
    expect(changed(calls)[0]).toMatchObject({ settings: { commission: { kind: 'flat', rate: '0.005', minimum: '0' } } })
  })

  it.each(['New account', 'Settings and rules'] as const)('keep the liquidity guard on while the account is public (%s)', async (item) => {
    const calls = server()
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, item)
    if (item === 'New account') await user.click(dialog.getByRole('switch', { name: /Customize trading rules/ }))
    const guard = dialog.getByRole('checkbox', { name: /Liquidity guard/ })
    const visible = dialog.getByRole('checkbox', { name: /Show on the public leaderboard/ })
    expect(visible).toHaveAccessibleDescription(/at least \$1,000, the liquidity guard always applies, and no money can be paid in or out while it is public/)
    const past = /The record begins with the next close: what the account did before does not count\./
    if (item === 'New account') expect(visible).not.toHaveAccessibleDescription(past)
    else expect(visible).toHaveAccessibleDescription(past)
    expect(guard).toBeEnabled()
    await user.click(visible)
    expect(guard).toBeChecked()
    expect(guard).toBeDisabled()
    if (item === 'New account') return
    await user.click(dialog.getByRole('button', { name: 'Save settings' }))
    await waitFor(() => expect(changed(calls)).toEqual([{ name: 'Practice', is_public: true }]))
  })
})

describe('an account on the leaderboard', () => {
  it('has to begin with a thousand dollars', async () => {
    const calls = server()
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'New account')
    await user.type(dialog.getByLabelText(/^Name/), 'Small')
    await user.type(dialog.getByLabelText(/^Starting cash/), '999')
    const create = dialog.getByRole('button', { name: 'Create account' })
    expect(create).toBeEnabled()
    await user.click(dialog.getByRole('checkbox', { name: /Show on the public leaderboard/ }))
    expect(create).toBeDisabled()
    expect(dialog.getByText('Between $1,000 and $1 billion.')).toBeInTheDocument()
    await retype(user, dialog.getByLabelText(/^Starting cash/), '1000')
    await user.click(create)
    await waitFor(() => expect(calls.filter((call) => call.method === 'POST').map((call) => call.body)).toMatchObject([{ is_public: true, starting_cash: '1000' }]))
  })

  it('takes no payments, and says what to do', async () => {
    server(makeAccount({ is_public: true }))
    openPage()
    const dialog = await openDialog(userEvent.setup(), 'Deposit or withdraw')
    expect(dialog.getByText(/Take the account off the leaderboard in its settings first\. Its record starts over/)).toBeInTheDocument()
    expect(dialog.queryByLabelText(/^Amount/)).not.toBeInTheDocument()
    expect(dialog.getByRole('button', { name: 'Deposit' })).toBeDisabled()
  })

  it.each([true, false])('is told that a reset counts as an attempt (public: %s)', async (isPublic) => {
    server(makeAccount({ is_public: isPublic }))
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'Reset')
    expect(dialog.queryByText(/On the leaderboard a new record begins, which counts as another attempt\./) !== null).toBe(isPublic)
    await user.type(dialog.getByLabelText(/^Starting cash/), '999')
    expect(dialog.getByRole('button', { name: 'Reset account' }).hasAttribute('disabled')).toBe(isPublic)
  })

  it('is told before it leaves that its record starts over', async () => {
    server(makeAccount({ is_public: true }))
    openPage()
    const dialog = await openDialog(userEvent.setup(), 'Settings and rules')
    expect(dialog.getByRole('checkbox', { name: /Show on the public leaderboard/ })).toHaveAccessibleDescription(/If you take it off the leaderboard, its record starts over when you put it back\./)
  })
})

describe('a request without an answer', () => {
  const lost = () => Promise.reject(new TypeError('Failed to fetch'))

  it('may have moved the cash: the form says so and shows the balance of now', async () => {
    const account = makeAccount({ cash: '50001.84' })
    const calls = server(account, (call) => {
      if (call.path !== '/accounts/12/cash') return undefined
      account.cash = '50501.84'
      return lost()
    })
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'Deposit or withdraw')
    expect(dialog.getByText(/Current cash: \$50,001\.84/)).toBeInTheDocument()
    await user.type(dialog.getByLabelText(/^Amount/), '500')
    await user.click(dialog.getByRole('button', { name: 'Deposit' }))
    const notice = await dialog.findByRole('alert')
    expect(notice).toHaveTextContent('No answer from the simulator')
    expect(notice).toHaveTextContent('The cash may have been moved: it was $50,001.84 before and is $50,501.84 now. Check this before you try again.')
    expect(dialog.getByText(/Current cash: \$50,501\.84/)).toBeInTheDocument()
    expect(notice).not.toHaveTextContent(/not moved/)
    expect(calls.filter((call) => call.path === '/accounts/12/cash')).toHaveLength(1)
  })

  it('leaves the balance open while it cannot be read either', async () => {
    let down = false
    server(undefined, (call) => {
      if (call.path === '/accounts/12/cash') down = true
      return down ? lost() : undefined
    })
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'Deposit or withdraw')
    await user.click(dialog.getByRole('radio', { name: 'Withdraw' }))
    await user.type(dialog.getByLabelText(/^Amount/), '500')
    await user.click(dialog.getByRole('button', { name: 'Withdraw' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('The cash may have been moved, and the balance cannot be read at the moment. Check it before you try again.')
  })

  it.each([
    { item: 'New account', button: 'Create account', path: '/accounts', says: 'The account may have been created. Look at the list of accounts before you try again.' },
    { item: 'Reset', button: 'Reset account', path: '/accounts/12/reset', says: 'The account may have been reset. Look at the list of accounts before you try again.' },
  ] as const)('does not claim that nothing happened ($item)', async ({ item, button, path, says }) => {
    const calls = server(undefined, (call) => (call.method === 'POST' && call.path === path ? lost() : undefined))
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, item)
    const asked = calls.filter((call) => call.method === 'GET' && call.path === '/accounts').length
    if (item === 'New account') await user.type(dialog.getByLabelText(/^Name/), 'Course')
    await user.click(dialog.getByRole('button', { name: button }))
    expect(await dialog.findByRole('alert')).toHaveTextContent(says)
    expect(dialog.queryByText(/was not/)).not.toBeInTheDocument()
    expect(calls.filter((call) => call.method === 'GET' && call.path === '/accounts').length).toBeGreaterThan(asked)
  })

  it('is told in a notice when the dialog was closed meanwhile', async () => {
    let lose: (error: Error) => void = () => {}
    server(undefined, (call) => (call.method === 'POST' && call.path === '/accounts' ? new Promise((_, reject) => (lose = reject)) : undefined))
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'New account')
    await user.type(dialog.getByLabelText(/^Name/), 'Course')
    await user.click(dialog.getByRole('button', { name: 'Create account' }))
    await user.click(dialog.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    lose(new TypeError('Failed to fetch'))
    expect(await screen.findByText('No answer from the simulator')).toBeInTheDocument()
    expect(screen.getByText('The account may have been created. Look at the list of accounts before you try again.')).toBeInTheDocument()
  })

  it('is not mixed up with a refusal, which names the field when the reason does not', async () => {
    server(undefined, (call) =>
      call.path === '/accounts/12/cash' ? apiError(422, 'validation_failed', 'The request is not valid.', { fields: [{ field: 'body.starting_cash', message: 'Input should be greater than 0', type: 'greater_than' }] }) : undefined,
    )
    openPage()
    const user = userEvent.setup()
    const dialog = await openDialog(user, 'Deposit or withdraw')
    await user.type(dialog.getByLabelText(/^Amount/), '500')
    await user.click(dialog.getByRole('button', { name: 'Deposit' }))
    const notice = await dialog.findByRole('alert')
    expect(notice).toHaveTextContent('The cash was not moved')
    expect(notice).toHaveTextContent('Starting cash: Input should be greater than 0')
  })
})
