import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeAccount, makeWorld, mockApi, type MockReply } from '@/features/trade/testing'
import { renderRoutes } from '@/test/render'

import { DeployDialog } from './DeployDialog'

afterEach(() => vi.unstubAllGlobals())

it('sends only the parameters of the strategy that is deployed', async () => {
  const strategy = (id: number, name: string, param: string) => ({ id, name, description: '', archived: false, current_version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec: { name, universe: ['AAPL'], params: { [param]: { value: 10, type: 'int' } } } })
  const strategies = [strategy(1, 'Trend', 'fast'), strategy(2, 'Reversion', 'lookback')]
  const calls = mockApi((call) => {
    if (call.path === '/accounts') return { body: [makeAccount()] }
    if (call.path === '/worlds') return { body: [] }
    if (call.path === '/strategies') return { body: { items: strategies, next_cursor: null } }
    const id = Number(/^\/strategies\/(\d+)/.exec(call.path)?.[1])
    if (id && call.path.endsWith('/versions')) return { body: { items: [], next_cursor: null } }
    if (id) return { body: strategies[id - 1] }
    if (call.path === '/deployments') return { status: 201, body: { id: 9 } }
    return undefined
  })
  const onDeployed = vi.fn()
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={() => {}} initial={{ strategyId: 1, version: null }} accountId={12} onDeployed={onDeployed} /> }])
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText('fast'), '7')
  await user.selectOptions(screen.getByLabelText(/^Strategy/), '2')
  await user.type(await screen.findByLabelText('lookback'), '20')
  expect(screen.queryByLabelText('fast')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Deploy bot' }))
  await waitFor(() => expect(onDeployed).toHaveBeenCalled())
  const sent = calls.filter((call) => call.method === 'POST' && call.path === '/deployments').map((call) => call.body as { strategy_id: number; params: object })
  expect(sent).toHaveLength(1)
  expect(sent[0]?.strategy_id).toBe(2)
  expect(sent[0]?.params).toEqual({ lookback: 20 })
})

it('keeps what was typed when Escape is pressed', async () => {
  mockApi(() => ({ body: { items: [], next_cursor: null } }))
  const onOpenChange = vi.fn()
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={onOpenChange} accountId={12} onDeployed={vi.fn()} /> }])
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText(/^Symbols/), 'AAPL')
  await user.keyboard('{Escape}')
  expect(onOpenChange).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onOpenChange).toHaveBeenCalledWith(false)
})

it('shows a refusal that would appear below the part in view, and names instruments of a generated market', async () => {
  const strategy = { id: 1, name: 'Trend', description: '', archived: false, current_version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec: { name: 'Trend', universe: ['AAPL'] } }
  mockApi((call) => {
    if (call.path === '/accounts') return { body: { items: [makeAccount({ world_id: 2, world_kind: 'replay' })], next_cursor: null } }
    if (call.path === '/worlds') return { body: { items: [makeWorld()], next_cursor: null } }
    if (call.path === '/strategies') return { body: { items: [strategy], next_cursor: null } }
    if (call.path === '/strategies/1') return { body: strategy }
    if (call.path === '/deployments') return { status: 422, body: { error: { code: 'unknown_symbol', message: "This account's world has no data for: AAPL" } } }
    return { body: { items: [], next_cursor: null } }
  })
  const reveal = vi.spyOn(Element.prototype, 'scrollIntoView')
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={() => {}} initial={{ strategyId: 1, version: null }} accountId={12} onDeployed={vi.fn()} /> }])
  const user = userEvent.setup()
  const deploy = screen.getByRole('button', { name: 'Deploy bot' })
  await waitFor(() => expect(deploy).toBeEnabled())
  await user.click(deploy)
  expect(await screen.findByText(/has no data for: AAPL/)).toBeVisible()
  expect(screen.getByText(/instruments of its own, such as SYN-ALFA/)).toBeVisible()
  expect(reveal.mock.contexts).toContain(screen.getByRole('alert'))
})

/** The dialog with one strategy and one account. `sent` gives the bots that were deployed. */
function open(spec: object, account: Parameters<typeof makeAccount>[0] = {}, answer: MockReply | Promise<MockReply> = { status: 201, body: { id: 9 } }) {
  const strategy = { id: 1, name: 'Trend', description: '', archived: false, version: 1, current_version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec: { name: 'Trend', universe: ['AAPL'], ...spec } }
  const calls = mockApi((call) => {
    if (call.path === '/accounts') return { body: [makeAccount(account)] }
    if (call.path === '/strategies') return { body: { items: [strategy], next_cursor: null } }
    if (call.path === '/strategies/1') return { body: strategy }
    if (call.path === '/deployments') return answer
    return { body: { items: [], next_cursor: null } }
  })
  const onDeployed = vi.fn()
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={() => {}} initial={{ strategyId: 1, version: null }} accountId={12} onDeployed={onDeployed} /> }])
  return { user: userEvent.setup(), onDeployed, sent: () => calls.filter((call) => call.method === 'POST').map((call) => call.body as { name: string; symbols?: string[] }) }
}

const ready = () => waitFor(() => expect(screen.getByRole('button', { name: 'Deploy bot' })).toBeEnabled())

it.each([
  { account: 'a cash account', rules: { kind: 'cash' as const, settings: { allow_short: true } }, warned: true },
  { account: 'a margin account that forbids it', rules: { kind: 'margin' as const, settings: { allow_short: false } }, warned: true },
  { account: 'a margin account that allows it', rules: { kind: 'margin' as const, settings: { allow_short: true } }, warned: false },
])('warns that short entries will be refused: $account', async ({ rules, warned }) => {
  open({ signals: { long_entry: 'close > 0', short_entry: 'close < 0' } }, rules)
  await ready()
  expect(screen.queryAllByText('This strategy sells short, which the account does not allow')).toHaveLength(warned ? 1 : 0)
})

it('says nothing about short selling for a strategy that only buys', async () => {
  open({ signals: { long_entry: 'close > 0', short_entry: null } })
  await ready()
  expect(screen.queryByText(/sells short/)).not.toBeInTheDocument()
})

it.each([
  { active: true, words: 'The bot may have been deployed, and then it trades already. Look at the list of bots before you try again.' },
  { active: false, words: 'The bot may have been deployed. Look at the list of bots before you try again.' },
])('does not claim that there is no bot when the answer is lost (it trades at once: $active)', async ({ active, words }) => {
  const lost = Promise.reject<MockReply>(new TypeError('Failed to fetch'))
  lost.catch(() => {})
  const { user, onDeployed } = open({}, {}, lost)
  await ready()
  const atOnce = screen.getByRole('switch', { name: /^Start trading at once/ })
  if (!active) await user.click(atOnce)
  await user.click(screen.getByRole('button', { name: 'Deploy bot' }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent(words)
  await user.click(atOnce) // for the next attempt
  expect(alert).toHaveTextContent(words)
  expect(screen.queryByText(/could not/i)).not.toBeInTheDocument()
  expect(onDeployed).not.toHaveBeenCalled()
})

it('starts in the choice of the strategy, also while the strategies are on their way', async () => {
  let arrive: (answer: MockReply) => void = () => {}
  mockApi((call) => (call.path === '/strategies' ? new Promise<MockReply>((resolve) => (arrive = resolve)) : { body: { items: [], next_cursor: null } }))
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={() => {}} accountId={12} onDeployed={vi.fn()} /> }])
  const strategy = await screen.findByLabelText(/^Strategy/)
  await waitFor(() => expect(strategy).toHaveFocus())
  expect(strategy).toBeEnabled()
  arrive({ body: { items: [{ id: 1, name: 'Trend', version: 1 }], next_cursor: null } })
  expect(await within(strategy).findByRole('option', { name: 'Trend' })).toBeInTheDocument()
  expect(strategy).toHaveFocus()
})

it('is sent with Enter from its fields', async () => {
  const { user, sent, onDeployed } = open({})
  await ready()
  const name = screen.getByLabelText<HTMLInputElement>(/^Bot name/)
  await user.type(name, 'My bot')
  // Enter presses the submit button of the form, wherever it stands on the page: a browser does, the test library does not.
  const button = screen.getByRole<HTMLButtonElement>('button', { name: 'Deploy bot' })
  expect(button.type).toBe('submit')
  expect(button.form).toBe(name.form)
  name.form?.requestSubmit(button)
  await waitFor(() => expect(onDeployed).toHaveBeenCalled())
  expect(sent()).toMatchObject([{ name: 'My bot' }])
})

it('names what cannot be a symbol, and reads BRK/B as BRK.B', async () => {
  const { user, sent, onDeployed } = open({})
  await ready()
  const symbols = screen.getByLabelText(/^Symbols/)
  await user.type(symbols, 'AAPL, S&P')
  await user.click(screen.getByRole('button', { name: 'Deploy bot' }))
  expect(symbols).toHaveAccessibleDescription(/“S&P” is not a symbol\./)
  expect(sent()).toEqual([])
  await user.clear(symbols)
  await user.type(symbols, 'aapl, brk/b')
  await user.click(screen.getByRole('button', { name: 'Deploy bot' }))
  await waitFor(() => expect(onDeployed).toHaveBeenCalled())
  expect(sent()).toMatchObject([{ symbols: ['AAPL', 'BRK.B'] }])
})
