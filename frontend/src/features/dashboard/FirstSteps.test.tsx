import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { apiError, makeAccount, makeCompetition, makeOrder, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import { FirstSteps } from './FirstSteps'

const page = (...items: unknown[]) => ({ body: { items, next_cursor: null } })
const LIVE = makeWorld({ id: 1, kind: 'live', name: 'Live market' })
const DEMO = { id: 1, name: 'Demo', system: true, demo: true }

/** The answers for a user who has done nothing yet; `extra` changes some of them. */
const answers = (extra: Record<string, MockReply> = {}) => (call: MockCall): MockReply =>
  ({
    '/accounts': page(),
    '/worlds': page(LIVE),
    '/backtests': page(),
    '/chat/threads': page(),
    '/llm/providers': { body: [DEMO] },
    '/competitions': page(),
    ...extra,
  })[call.path]

const DONE: Record<string, MockReply> = {
  '/accounts': page(makeAccount({ id: 12, open_orders: 1 })),
  '/worlds': page(LIVE, makeWorld({ id: 2, kind: 'replay' })),
  '/backtests': page({ id: 1, status: 'done' }),
  '/chat/threads': page({ id: 1 }),
}

const setFirstSteps = vi.fn(async (_shown: boolean) => {})
const show = (firstSteps = true) => renderRoutes([{ path: '/', element: <FirstSteps /> }], { path: '/', preferences: { firstSteps, setFirstSteps } })
const list = () => screen.findByRole('list', { name: 'First steps' })
const done = (steps: HTMLElement) =>
  within(steps)
    .getAllByRole('listitem')
    .filter((item) => within(item).queryByText('(done)'))
    .map((item) => within(item).getByRole('link').textContent)

beforeEach(() => {
  setFirstSteps.mockReset().mockResolvedValue(undefined)
})
afterEach(() => vi.unstubAllGlobals())

describe('FirstSteps', () => {
  it('leads a new user to each step', async () => {
    mockApi(answers())
    show()
    const steps = await list()
    expect(within(steps).getAllByRole('link').map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Create a paper account', '/simulator/accounts'],
      ['Place a first order', '/trade'],
      ['Start a replay world', '/simulator/worlds'],
      ['Backtest a template', '/strategies?tab=templates'],
      ['Ask the copilot', '/ai/copilot'],
      ['Connect your own model', '/settings/providers'],
    ])
    expect(done(steps)).toEqual([])
    expect(screen.getByText(/^0 of 5 done/)).toBeInTheDocument()
    expect(setFirstSteps).not.toHaveBeenCalled()
  })

  it('ticks what was done: an old order of a closed account, an archived conversation, an own provider', async () => {
    mockApi((call) => {
      if (call.path === '/chat/threads') return call.query.get('archived') === 'true' ? page({ id: 4 }) : page()
      if (call.path === '/accounts/13/orders') return page(makeOrder({ account_id: 13, status: 'filled' }))
      if (call.path === '/accounts/12/orders') return page()
      return answers({
        '/accounts': page(makeAccount({ id: 12, open_orders: 0, positions_count: 0 }), makeAccount({ id: 13, open_orders: 0, positions_count: 0, status: 'closed' })),
        '/llm/providers': { body: [DEMO, { id: 5, name: 'Mine', system: false, demo: false }] },
      })(call)
    })
    show()
    expect(done(await list())).toEqual(['Create a paper account', 'Place a first order', 'Ask the copilot', 'Connect your own model'])
    expect(screen.getByText(/^3 of 5 done/)).toBeInTheDocument()
  })

  it.each([
    { name: 'open', competition: { is_member: false, state: 'running', visibility: 'public', members: 3, max_members: 10 }, step: 'Join a competition' },
    { name: 'finished', competition: { is_member: false, state: 'finished', visibility: 'public', members: 3, max_members: 10 }, step: 'Start a replay world' },
  ] as const)('offers a competition only while one can be joined ($name)', async ({ competition, step }) => {
    const base = makeCompetition()
    mockApi(answers({ '/competitions': page({ ...base, ...competition, rules: { ...base.rules, late_join: true } }) }))
    show()
    expect(within(await list()).getAllByRole('link')[2]).toHaveTextContent(step)
  })

  it.each([
    { name: 'a member of a competition', held: { world_kind: 'live', competition_id: 3 }, step: 'Join a competition' },
    { name: 'the owner of a replay world while a competition is open', held: { world_kind: 'replay', competition_id: null }, step: 'Start a replay world' },
  ] as const)('ticks what the user has really done ($name)', async ({ held, step }) => {
    const base = makeCompetition()
    const open = { ...base, is_member: false, state: 'running', visibility: 'public', members: 3, max_members: 10, rules: { ...base.rules, late_join: true } }
    mockApi(answers({ '/accounts': page(makeAccount({ open_orders: 1, ...held })), '/competitions': page(open) }))
    show()
    expect(done(await list())).toEqual(['Create a paper account', 'Place a first order', step])
  })

  it('draws nothing before the last answer is in', async () => {
    let answer: (reply: MockReply) => void = () => {}
    const late = new Promise<MockReply>((resolve) => (answer = resolve))
    const calls = mockApi((call) => (call.path === '/backtests' ? late : answers(DONE)(call)))
    show()
    await waitFor(() => expect(calls.map((call) => call.path)).toEqual(expect.arrayContaining(['/accounts', '/worlds', '/backtests', '/chat/threads', '/llm/providers', '/competitions'])))
    expect(screen.queryByRole('list', { name: 'First steps' })).not.toBeInTheDocument()
    await act(async () => answer(page({ id: 1, status: 'done' })))
    await waitFor(() => expect(setFirstSteps).toHaveBeenCalledExactlyOnceWith(false))
    // All five are done and the optional one is not: the card never appears.
    expect(screen.queryByRole('list', { name: 'First steps' })).not.toBeInTheDocument()
  })

  it('stays away when it cannot tell what was done', async () => {
    const calls = mockApi(answers({ ...DONE, '/backtests': apiError(500, 'internal', 'No.') }))
    show()
    await waitFor(() => expect(calls.some((call) => call.path === '/backtests')).toBe(true))
    await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(6))
    expect(screen.queryByRole('list', { name: 'First steps' })).not.toBeInTheDocument()
    expect(setFirstSteps).not.toHaveBeenCalled()
  })

  it('goes away when dismissed, and comes back if that could not be stored', async () => {
    mockApi(answers())
    let fail: (error: Error) => void = () => {}
    setFirstSteps.mockImplementation(() => new Promise((_, reject) => (fail = reject)))
    show()
    await list()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Dismiss the first steps' }))
    expect(setFirstSteps).toHaveBeenCalledExactlyOnceWith(false)
    expect(screen.queryByRole('list', { name: 'First steps' })).not.toBeInTheDocument()
    await act(async () => fail(new Error('offline')))
    expect(await list()).toBeInTheDocument()
    expect(screen.getByText('Could not hide the first steps')).toBeInTheDocument()
  })

  it('leaves the keyboard in the page when it is dismissed', async () => {
    mockApi(answers())
    renderRoutes([{ path: '/', element: <main id="main" tabIndex={-1}><FirstSteps /></main> }], { path: '/', preferences: { firstSteps: true, setFirstSteps } })
    await list()
    screen.getByRole('button', { name: 'Dismiss the first steps' }).focus()
    await userEvent.setup().keyboard('{Enter}')
    expect(screen.queryByRole('list', { name: 'First steps' })).not.toBeInTheDocument()
    expect(screen.getByRole('main')).toHaveFocus()
  })

  it('asks the server nothing once it is over', () => {
    const calls = mockApi(answers())
    show(false)
    expect(screen.queryByRole('list', { name: 'First steps' })).not.toBeInTheDocument()
    expect(calls).toEqual([])
  })
})
