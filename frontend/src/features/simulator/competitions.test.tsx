import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { NoAccount } from '../trade/NoAccount'
import { apiError, makeCompetition, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { Competition, CompetitionStanding, CompetitionStandings } from '../trade/types'
import type { useCompetitionStandings } from './competitionApi'
import { parseSymbols } from './CompetitionForms'
import { CompetitionPage } from './CompetitionPage'
import { assignSlots, CompetitionStandingsView, standingsSeries } from './CompetitionStandings'
import { CompetitionsPage } from './CompetitionsPage'
import { competitionRules } from './competitionText'

afterEach(() => vi.unstubAllGlobals())

const STANDINGS: CompetitionStandings = {
  state: 'running',
  final: false,
  ranked_by: 'return',
  benchmark: 'SYN-MKTX',
  as_of_ts: '2024-01-03T21:00:00Z',
  entries: [
    { rank: 1, name: 'Mia', is_me: false, withdrawn: false, equity: '101500.00', return_pct: 0.015, max_drawdown: -0.01, trades: 3, unranked: null, trades_missing: 0, excess_return: 0.005 },
    { rank: 2, name: 'Alice', is_me: true, withdrawn: false, equity: '99000.00', return_pct: -0.01, max_drawdown: -0.02, trades: 1, unranked: null, trades_missing: 0, excess_return: -0.02 },
    { rank: null, name: 'Zoe', is_me: false, withdrawn: true, equity: '100000.00', return_pct: 0, max_drawdown: 0, trades: 0, unranked: 'withdrawn', trades_missing: 0, excess_return: null },
  ],
  standstill: null,
  lines: [
    { entry: 0, points: [{ ts: '2024-01-02T21:00:00Z', equity: 100000 }, { ts: '2024-01-03T21:00:00Z', equity: 101500 }] },
    { entry: 1, points: [{ ts: '2024-01-02T21:00:00Z', equity: 100000 }, { ts: '2024-01-03T21:00:00Z', equity: 99000 }] },
  ],
}

const ROUTES = [
  { path: '/simulator/competitions', element: <CompetitionsPage /> },
  { path: '/simulator/competitions/:competitionId', element: <CompetitionPage /> },
]

function server(competition: Competition, extra?: (call: MockCall) => MockReply | Promise<MockReply>, world = makeWorld({ owned: false, can_control: competition.can_manage, competition_id: competition.id })) {
  return mockApi((call) => {
    const reply = extra?.(call)
    if (reply) return reply
    if (call.path === '/competitions' && call.method === 'GET') return { body: { items: [competition], next_cursor: null } }
    if (call.path === '/competitions/5' && call.method === 'GET') return { body: competition }
    if (call.path === '/competitions/5/standings') return { body: STANDINGS }
    if (call.path === '/worlds/2') return { body: world }
    return undefined
  })
}

const openPage = (path = '/simulator/competitions/5') => renderRoutes(ROUTES, { path })

describe('one competition', () => {
  it('shows a member the standings and the clock, without the controls of the organizer', async () => {
    server(makeCompetition())
    openPage()
    const table = await screen.findByRole('table', { name: 'Standings' })
    await within(table).findByText('Mia')
    // The time below the table is one of the competition's market, not today's.
    expect(within(screen.getByText(/^As of/)).getByText('sim')).toBeInTheDocument()
    const rows = within(table).getAllByRole('row').slice(1)
    expect(rows).toHaveLength(3)
    expect(rows[0]).toHaveTextContent(/1\s*Mia.*\+1\.50%/)
    expect(rows[1]).toHaveTextContent('You')
    expect(rows[2]).toHaveTextContent('—')
    expect(rows[2]).toHaveTextContent('Withdrawn')

    const clock = await screen.findByRole('region', { name: 'Clock of Time machine' })
    expect(clock).toHaveTextContent('The organizer of the competition moves this clock.')
    expect(screen.queryByRole('button', { name: 'Step 1 day' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Join' })).not.toBeInTheDocument()

    await userEvent.setup().click(screen.getByRole('button', { name: 'Manage' }))
    expect((await screen.findAllByRole('menuitem')).map((item) => item.textContent)).toEqual(['Leave the competition'])
  })

  it('leads whoever takes part already from the code to the competition', async () => {
    const competition = makeCompetition({ is_member: true })
    server(competition, (call) => (call.path === '/competitions/find' ? { body: competition } : undefined))
    const { router } = openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Join with a code' }))
    await user.type(await screen.findByLabelText(/^Join code/), 'GOOD{Enter}')
    await waitFor(() => expect(router.state.location.pathname).toBe('/simulator/competitions/5'))
  })

  it('gives the organizer the clock and a new join code, shown once', async () => {
    const calls = server(makeCompetition({ is_organizer: true, can_manage: true, is_member: false, account_id: null, state: 'scheduled' }), (call) => (call.path === '/competitions/5/join-code' ? { body: { join_code: 'ABCD-EFGH-JKMN-PQRS' } } : undefined))
    openPage()
    const user = userEvent.setup()
    expect(await screen.findByRole('button', { name: 'Step 1 day' })).toBeEnabled()
    expect(screen.getByText(/It starts with the first step of the clock/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Join' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Manage' }))
    await user.click(await screen.findByRole('menuitem', { name: 'New join code' }))
    await user.click(await screen.findByRole('button', { name: 'Make a new code' }))
    expect(await screen.findByTestId('join-code')).toHaveTextContent('ABCD-EFGH-JKMN-PQRS')
    await user.keyboard('{Escape}')
    expect(screen.getByTestId('join-code')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByText('ABCD-EFGH-JKMN-PQRS')).not.toBeInTheDocument())
    expect(calls.filter((call) => call.path === '/competitions/5/join-code')).toHaveLength(1)
  })

  it('says what a new join code did when its answer is lost, as no page can show it', async () => {
    server(makeCompetition({ is_organizer: true, can_manage: true, is_member: false, account_id: null, state: 'scheduled' }), (call) => (call.path === '/competitions/5/join-code' ? Promise.reject(new TypeError('Failed to fetch')) : undefined))
    openPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Manage' }))
    await user.click(await screen.findByRole('menuitem', { name: 'New join code' }))
    await user.click(await screen.findByRole('button', { name: 'Make a new code' }))
    expect(await screen.findByText('No answer from the server. A new code may have been made, and then the one before has stopped working. No page shows it: make another one.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Make a new code' })).toBeEnabled()
  })

  it('keeps a changed description until it is saved or given up', async () => {
    server(makeCompetition({ is_organizer: true, can_manage: true, state: 'scheduled' }))
    openPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Manage' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Edit' }))
    await user.click(await screen.findByLabelText(/^Description/))
    await user.paste('Ten sessions, one lesson.')
    await user.keyboard('{Escape}')
    expect(screen.getByLabelText(/^Description/)).toHaveValue('Ten sessions, one lesson.')
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByLabelText(/^Description/)).not.toBeInTheDocument())
  })

  it('asks an outsider neither for the world nor for the standings, and explains the look-ahead of real history', async () => {
    const calls = server(makeCompetition({ visibility: 'public', market: 'history', state: 'scheduled', is_member: false, account_id: null }))
    openPage()
    expect(await screen.findByRole('button', { name: 'Join' })).toBeEnabled()
    expect(screen.getByText('The standings are visible to those who take part.')).toBeInTheDocument()
    expect(screen.getByText(/Real history is public/)).toBeInTheDocument()
    expect(calls.map((call) => call.path)).not.toContain('/worlds/2')
    expect(calls.map((call) => call.path)).not.toContain('/competitions/5/standings')
  })

  it('names the bots and agents that are deleted when one leaves before the start, or deletes the competition', async () => {
    server(makeCompetition({ state: 'scheduled', is_organizer: true, can_manage: true }))
    openPage()
    const user = userEvent.setup()
    const ask = async (item: string) => {
      await user.click(await screen.findByRole('button', { name: 'Manage' }))
      await user.click(await screen.findByRole('menuitem', { name: item }))
      return screen.findByRole('alertdialog')
    }
    expect(await ask('Leave the competition')).toHaveTextContent('Your account in it is removed, with its bots and agents. You can join again before the start.')
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await ask('Delete the competition')).toHaveTextContent('The competition is removed for everybody, with its accounts, their orders, bots and agents, and the standings. This cannot be undone.')
  })

  it.each([
    { visibility: 'private', can_manage: false, back: 'You can join again before the start, with the join code.', next: 'the list, as the competition hides itself' },
    { visibility: 'private', can_manage: true, back: 'You can join again before the start.', next: 'the page of the competition' },
    { visibility: 'public', can_manage: false, back: 'You can join again before the start.', next: 'the page of the competition' },
  ] as const)('leads after leaving before the start to $next ($visibility, organizer: $can_manage)', async ({ visibility, can_manage, back, next }) => {
    let member = true
    server(makeCompetition({ state: 'scheduled', visibility, can_manage, is_organizer: can_manage }), (call) => {
      if (call.path === '/competitions/5/leave') member = false
      if (member) return undefined
      if (call.path === '/competitions/5' && visibility === 'private' && !can_manage) return apiError(404, 'competition_not_found', 'This competition does not exist.')
      return call.path === '/competitions/5/leave' ? { body: null } : undefined
    })
    const { router } = openPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Manage' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Leave the competition' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(back)
    await user.click(within(dialog).getByRole('button', { name: 'Leave' }))
    expect(await screen.findByText('You have left the competition')).toBeInTheDocument()
    await waitFor(() => expect(router.state.location.pathname).toBe(next.startsWith('the list') ? '/simulator/competitions' : '/simulator/competitions/5'))
    await waitFor(() => expect(screen.queryByText('This competition does not exist')).not.toBeInTheDocument())
  })

  it.each(['settling', 'finished'] as const)('speaks of the standings below only to those who see them (%s)', async (state) => {
    const live = makeCompetition({ state, market: 'live', visibility: 'public', is_member: false, account_id: null })
    server(live)
    const outside = openPage()
    expect(await screen.findByText('The standings are visible to those who take part.')).toBeInTheDocument()
    expect(screen.getByText('The competition is over')).toBeInTheDocument()
    expect(screen.queryByText(/The standings below/)).not.toBeInTheDocument()
    outside.unmount()

    server({ ...live, is_member: true }, (call) => (call.path === '/competitions/5/standings' ? { body: { ...STANDINGS, state, final: state === 'finished' } } : undefined))
    openPage()
    expect(await screen.findByText(state === 'finished' ? 'The standings below are final.' : /The standings below are preliminary/)).toBeInTheDocument()
  })

  it.each(['settling', 'finished'] as const)('says nothing about standings that could not be loaded (%s)', async (state) => {
    server(makeCompetition({ state, market: 'live' }), (call) => (call.path === '/competitions/5/standings' ? apiError(503, 'database_unavailable', 'Try again.') : undefined))
    openPage()
    expect(await screen.findByText('Could not load standings', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.getByText('The competition is over')).toBeInTheDocument()
    expect(screen.queryByText(/The standings below/)).not.toBeInTheDocument()
  })

  it('does not offer to join a running competition that takes nobody late', async () => {
    server(makeCompetition({ visibility: 'public', is_member: false, account_id: null }))
    openPage()
    expect(await screen.findByText('It has started and takes no more members.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Join' })).not.toBeInTheDocument()
  })

  it('says that the result is final and offers no more trading', async () => {
    server(makeCompetition({ state: 'finished' }), (call) => (call.path === '/competitions/5/standings' ? { body: { ...STANDINGS, state: 'finished', final: true } } : undefined))
    openPage()
    expect(await screen.findByText('Final standings')).toBeInTheDocument()
    expect(screen.getByText(/This result does not change any more/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Trade' })).not.toBeInTheDocument()
  })

  it('says that the standings are the last ones at its own prices while it stands still', async () => {
    const standstill = { kind: 'real' as const, current: 'generated' as const, as_of_ts: null, message: 'This account trades at real prices.' }
    server(makeCompetition(), (call) => (call.path === '/competitions/5/standings' ? { body: { ...STANDINGS, standstill } } : undefined))
    openPage()
    expect(await screen.findByText('This competition stands still')).toBeInTheDocument()
    expect(screen.getByText(/trade at real prices, but the server has others now/)).toBeInTheDocument()
  })

  it.each([
    { market: 'history' as const, seconds: 3, waits: false },
    { market: 'live' as const, seconds: 10, waits: true },
  ])('asks again until the final standings are there ($market)', async ({ market, seconds, waits }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let finished = false
      let asked = 0
      const running = makeCompetition({ state: 'settling', market })
      server(running, (call) => {
        if (finished && call.path === '/competitions/5') return { body: { ...running, state: 'finished' } }
        if (!finished || call.path !== '/competitions/5/standings') return undefined
        // The first answer is from just before the end.
        return (asked += 1) === 1 ? undefined : { body: { ...STANDINGS, state: 'finished', final: true } }
      })
      openPage()
      expect(await screen.findByText(/final standings are being made/)).toBeInTheDocument()
      expect(screen.queryByText(/about 20 minutes, until the closing prices are settled/) !== null).toBe(waits)
      expect(await screen.findByText('Mia')).toBeInTheDocument()
      finished = true
      await vi.advanceTimersByTimeAsync(seconds * 1_000 + 100)
      expect(await screen.findByText('Finished')).toBeInTheDocument()
      // The table is still that from before the end, and nothing on the page calls it final.
      expect(screen.getByText(/final standings are being made/)).toBeInTheDocument()
      expect(screen.queryByText('The standings below are final.')).not.toBeInTheDocument()
      await vi.advanceTimersByTimeAsync(6_500)
      expect(await screen.findByText('Final standings')).toBeInTheDocument()
      expect(screen.getByText('The standings below are final.')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each(['generated', 'history'] as const)('follows the clock for an administrator who only looks on, whom no event reaches ($0)', async (market) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const competition = makeCompetition({ market, is_member: false, account_id: null, can_manage: true })
      const world = makeWorld({ owned: false, can_control: true, competition_id: 5 })
      let standings = STANDINGS
      const calls = server(competition, (call) => (call.path === '/competitions/5/standings' ? { body: standings } : undefined), world)
      const asked = () => calls.filter((call) => call.path === '/competitions/5/standings').length
      openPage()
      const clock = await screen.findByRole('region', { name: 'Clock of Time machine' })
      expect(await screen.findByText(/^As of/)).toHaveTextContent('Jan 3, 2024')

      Object.assign(world, { now_ts: '2024-01-04T21:00:00Z', last_session: '2024-01-04' })
      standings = { ...STANDINGS, as_of_ts: '2024-01-04T21:00:00Z' }
      await vi.advanceTimersByTimeAsync(30_500)
      await waitFor(() => expect(clock).toHaveTextContent('Jan 4, 2024'))
      await waitFor(() => expect(screen.getByText(/^As of/)).toHaveTextContent('Jan 4, 2024'))

      // Once the page knows that the clock plays, it follows as closely as that of a member.
      world.status = 'running'
      await vi.advanceTimersByTimeAsync(30_500)
      await waitFor(() => expect(clock).toHaveTextContent('Playing'))
      const before = asked()
      await vi.advanceTimersByTimeAsync(9_500)
      expect(asked()).toBeGreaterThanOrEqual(before + 2)
      Object.assign(world, { now_ts: '2024-01-12T21:00:00Z', last_session: '2024-01-12' })
      await vi.advanceTimersByTimeAsync(3_500)
      await waitFor(() => expect(clock).toHaveTextContent('Jan 12, 2024'))

      competition.state = 'finished'
      standings = { ...standings, state: 'finished', final: true }
      await vi.advanceTimersByTimeAsync(6_500)
      expect(await screen.findByText('Final standings')).toBeInTheDocument()
      const total = calls.length
      await vi.advanceTimersByTimeAsync(61_000)
      expect(calls.length).toBe(total)
    } finally {
      vi.useRealTimers()
    }
  })

  it('leaves it to the events to tell a member of a competition whose clock stands', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const calls = server(makeCompetition())
      openPage()
      expect(await screen.findByText('Mia')).toBeInTheDocument()
      const total = calls.length
      await vi.advanceTimersByTimeAsync(61_000)
      expect(calls.length).toBe(total)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('the rules', () => {
  const RULES = { ...makeCompetition().rules, late_join: true, max_position_pct: 0.25, min_price: '5.00', min_trades: 3, rank_by: 'excess_return' as const }

  it('are all named on the page before joining', async () => {
    server(makeCompetition({ visibility: 'public', state: 'scheduled', is_member: false, account_id: null, rules: RULES }))
    openPage()
    expect(await screen.findByText('At most 25% of the equity in one instrument')).toBeInTheDocument()
    expect(screen.getByText('Lowest share price').closest('div')).toHaveTextContent('$5.00')
    expect(screen.getByText('Trades needed for a rank').closest('div')).toHaveTextContent('3')
    expect(screen.getByText('Difference to the benchmark since joining')).toBeInTheDocument()
    expect(screen.getByText(/Read them before you join/)).toBeInTheDocument()
  })

  const SETTINGS = {
    commission: { kind: 'per_share', rate: '0.0035', minimum: '0.35', max_pct: '0.01' },
    slippage_bps: '2.5',
    crypto_slippage_bps: '7',
    spread_bps: '3',
    allow_fractional: false,
    allow_short: true,
    initial_margin: '0.505',
    maintenance_long: '0.45',
    maintenance_short: '0.48',
    margin_rate_apr: '0.25',
    borrow_rate_apr: '0.4',
    liquidity_guard: true,
    limit_fill: 'through',
    max_participation: '0.05',
    max_open_orders: 20,
  }
  /** What the list of rules says, by the label of the row. */
  const listed = (settings: Record<string, unknown>, market: Competition['market'] = 'history', account_kind: 'cash' | 'margin' = 'margin') =>
    Object.fromEntries(competitionRules(makeCompetition({ market, rules: { ...RULES, account_kind, settings } })).map((item) => [item.label, item.value]))

  it('give every cost and every limit as exactly as the organizer has set it', () => {
    expect(listed(SETTINGS)).toMatchObject({
      Commission: '$0.0035 per share, at least $0.35 per order, at most 1% of the order value',
      Slippage: '2.5 bps, coins 7 bps',
      'Limit orders': 'Fill when the price trades through the limit',
      "Share of a day's volume": 'At most 5% per order',
      'Fractional quantities': 'Not allowed',
      'Liquidity guard': 'On',
      'Short selling': 'Allowed',
      'Initial margin': '50.5%',
      'Maintenance margin': '45% of long positions, 48% of short positions',
      'Margin interest': '25% a year',
      'Borrow fee': '40% a year',
      'Working orders': 'At most 20 at once, bracket exits included',
    })
    expect(listed(SETTINGS, 'live')).toMatchObject({ Spread: '3 bps on each side of the price', 'Limit orders': 'Fill when the price touches the limit' })
  })

  it('give a commission in the terms of its kind, without what has no effect on it', () => {
    const commission = (value: Record<string, string | null>) => listed({ commission: value }).Commission
    expect(commission({ kind: 'percent', rate: '0.00125', minimum: '1.5', max_pct: '0.01' })).toBe('0.125% of the order value, at least $1.50 per order')
    expect(commission({ kind: 'flat', rate: '1.255', minimum: '2', max_pct: '0.01' })).toBe('$1.255 per order')
    expect(commission({ kind: 'per_share', rate: '0.005', minimum: '0', max_pct: null })).toBe('$0.005 per share')
    expect(commission({ kind: 'none', rate: '0', minimum: '0', max_pct: null })).toBe('None')
  })

  it('name the days that a replay plays', () => {
    const sessions = (calendar: Competition['calendar']) => competitionRules(makeCompetition({ calendar })).find((item) => item.label === 'Sessions')?.value
    expect(sessions('XNYS')).toBe('The trading days of the New York Stock Exchange')
    expect(sessions('24x7')).toBe('Every day')
    expect(sessions(null)).toBeUndefined()
  })

  it('are the same list in every market, with what holds there', () => {
    const live = listed(SETTINGS, 'live')
    expect(Object.keys(live)).toEqual(Object.keys(listed(SETTINGS)))
    expect(live).toMatchObject({ "Share of a day's volume": 'No limit' })
    expect(listed(SETTINGS, 'generated')).toMatchObject({ Spread: 'None' })
  })

  // A replay has no quotes and so no spread. On live quotes a limit order fills when they reach the limit, up to its whole quantity.
  it.each([
    { market: 'live', silent: ['limit_fill', 'max_participation'] },
    { market: 'history', silent: ['spread_bps'] },
    { market: 'generated', silent: ['spread_bps'] },
  ] as const)('name every setting that has an effect in the market ($market)', ({ market, silent }) => {
    const base = listed({ allow_short: true }, market)
    const unnamed = Object.entries(SETTINGS).filter(([key, value]) => JSON.stringify(listed({ allow_short: true, [key]: key === 'allow_short' ? false : value }, market)) === JSON.stringify(base))
    expect(unnamed.map(([key]) => key).sort()).toEqual([...silent])
  })

  it('leave out what concerns margin accounts only, and short sales where there are none', () => {
    const cash = Object.keys(listed(SETTINGS, 'history', 'cash'))
    for (const label of ['Initial margin', 'Maintenance margin', 'Margin interest', 'Borrow fee']) expect(cash).not.toContain(label)
    const long = listed({ ...SETTINGS, allow_short: false })
    expect(long).toMatchObject({ 'Short selling': 'Not allowed', 'Maintenance margin': '45%' })
    expect(long).not.toHaveProperty('Borrow fee')
  })

  it('list a member with too few trades last, without a rank and with the number that is missing', async () => {
    const standings: CompetitionStandings = {
      ...STANDINGS,
      ranked_by: 'excess_return',
      entries: [STANDINGS.entries[0]!, { ...STANDINGS.entries[1]!, rank: null, unranked: 'too_few_trades', trades_missing: 2 }, STANDINGS.entries[2]!],
    }
    server(makeCompetition({ rules: RULES }), (call) => (call.path === '/competitions/5/standings' ? { body: standings } : undefined))
    openPage()
    const table = await screen.findByRole('table', { name: 'Standings' })
    const mine = (await within(table).findByText('You')).closest('tr') as HTMLElement
    expect(mine).toHaveTextContent('2 more trades needed for a rank')
    expect(mine).toHaveTextContent('\u22122.00%')
    expect(within(table).getByTitle('Not given for members who have withdrawn.')).toBeInTheDocument()
    expect(screen.getByText(/Ranked by the difference to the benchmark\. The benchmark is SYN-MKTX/)).toBeInTheDocument()
  })
})

describe('the list', () => {
  it('shows the rules behind a code before joining, and says no more than that a wrong one is not valid', async () => {
    const competition = makeCompetition({ rules: { ...makeCompetition().rules, max_position_pct: 0.3333 } })
    const calls = server(competition, (call) => {
      if (call.path !== '/competitions/join' && call.path !== '/competitions/find') return undefined
      const found = { ...competition, is_member: call.path === '/competitions/join' }
      return (call.body as { code: string }).code === 'GOOD' ? { body: found } : apiError(404, 'invalid_join_code', 'This join code is not valid.')
    })
    const { router } = openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Join with a code' }))
    const field = await screen.findByLabelText(/^Join code/)
    await user.type(field, 'WRONG')
    await user.click(screen.getByRole('button', { name: 'Show the rules' }))
    expect(await screen.findByText(/This join code is not valid/)).toBeInTheDocument()
    await user.clear(field)
    await user.type(field, ' GOOD ')
    await user.click(screen.getByRole('button', { name: 'Show the rules' }))
    expect(await screen.findByRole('dialog', { name: 'Join Spring cup?' })).toHaveTextContent('At most 33.33% of the equity in one instrument')
    expect(calls.some((call) => call.path === '/competitions/join')).toBe(false)
    await user.click(screen.getByRole('button', { name: 'Join' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/simulator/competitions/5'))
    expect(calls.filter((call) => call.path === '/competitions/join').at(-1)?.body).toEqual({ code: 'GOOD' })
  })

  it('leads to the competition when the answer to joining was lost and the code is sent once more', async () => {
    const competition = makeCompetition({ is_member: false, account_id: null })
    let member = false
    server(competition, (call) => {
      if (call.path === '/competitions/find') return { body: { ...competition, is_member: member } }
      if (call.path !== '/competitions/join') return undefined
      if (member) return apiError(409, 'already_member', 'You already take part in this competition.')
      member = true
      return apiError(504, 'gateway_timeout', 'The server took too long to answer.')
    })
    const { router } = openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Join with a code' }))
    await user.type(await screen.findByLabelText(/^Join code/), 'GOOD{Enter}')
    await user.click(await screen.findByRole('button', { name: 'Join' }))
    expect(await screen.findByText('No answer from the simulator')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Join' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/simulator/competitions/5'))
    expect(screen.getByText('Joined')).toBeInTheDocument()
  })

  it('creates a private competition on a generated market and shows its code before it opens', async () => {
    const competition = makeCompetition({ is_organizer: true, can_manage: true, is_member: false, account_id: null })
    const calls = server(competition, (call) => (call.path === '/competitions' && call.method === 'POST' ? { status: 201, body: { ...competition, join_code: 'ABCD-EFGH-JKMN-PQRS' } } : undefined))
    const { router } = openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New competition' }))
    // Pasted: one input event per text. Each event renders the whole dialog, and single keys are not what is tested.
    await user.click(await screen.findByLabelText(/^Name/))
    await user.paste('Spring cup')
    // What was typed is not thrown away by a stray key.
    await user.keyboard('{Escape}')
    expect(screen.getByLabelText(/^Name/)).toHaveValue('Spring cup')
    const submit = screen.getByRole('button', { name: 'Create competition' })
    expect(submit).toBeDisabled()
    await user.type(screen.getByLabelText(/^First day/), '2024-01-02')
    await user.type(screen.getByLabelText(/^Last day/), '2024-03-28')
    await user.click(screen.getByLabelText(/^Allowed symbols/))
    await user.paste('syn-alfa, SYN-BYTE syn-alfa')
    await user.click(screen.getByLabelText('AI agents may trade'))
    // Ranking by the difference to the benchmark is offered only where members can join later.
    expect(screen.queryByRole('radio', { name: 'Difference to the benchmark' })).not.toBeInTheDocument()
    await user.click(screen.getByLabelText('Joining is possible after the start'))
    await user.click(screen.getByRole('radio', { name: 'Difference to the benchmark' }))
    await user.type(screen.getByLabelText(/^Largest position/), '4')
    expect(submit).toBeDisabled()
    await user.type(screen.getByLabelText(/^Largest position/), '0')
    await user.type(screen.getByLabelText(/^Lowest share price/), '2.5')
    await user.type(screen.getByLabelText(/^Trades needed for a rank/), '5')
    await user.click(submit)
    expect(await screen.findByTestId('join-code')).toHaveTextContent('ABCD-EFGH-JKMN-PQRS')
    expect(calls.find((call) => call.path === '/competitions' && call.method === 'POST')?.body).toMatchObject({
      name: 'Spring cup',
      market: 'generated',
      visibility: 'private',
      start: '2024-01-02',
      end: '2024-03-28',
      symbols: ['SYN-ALFA', 'SYN-BYTE'],
      allow_bots: true,
      allow_agents: false,
      late_join: true,
      max_position_pct: '0.4',
      min_price: '2.5',
      min_trades: 5,
      rank_by: 'excess_return',
    })
    await user.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/simulator/competitions/5'))
  })

  it('says that the join code was not shown when the form was closed before the answer', async () => {
    const competition = makeCompetition({ is_organizer: true, can_manage: true, is_member: false, account_id: null, name: 'Spring cup' })
    let answer: (reply: MockReply) => void = () => {}
    mockApi((call) => (call.method === 'POST' ? new Promise<MockReply>((resolve) => { answer = resolve }) : { body: { items: [], next_cursor: null } }))
    openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New competition' }))
    await user.click(await screen.findByLabelText(/^Name/))
    await user.paste('Spring cup')
    await user.type(screen.getByLabelText(/^First day/), '2024-01-02')
    await user.type(screen.getByLabelText(/^Last day/), '2024-03-28')
    await user.click(screen.getByRole('button', { name: 'Create competition' }))
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    answer({ status: 201, body: { ...competition, join_code: 'ABCD-EFGH-JKMN-PQRS' } })
    expect(await screen.findByText('Competition created')).toBeInTheDocument()
    expect(screen.getByText(/its join code was not shown. Make a new one/)).toBeInTheDocument()
    expect(screen.queryByTestId('join-code')).not.toBeInTheDocument()
  })

  it('checks the starting cash and the rules beside their fields, and shows what an empty starting cash gives', async () => {
    server(makeCompetition(), (call) => (call.path === '/meta' ? { body: { data_mode: 'synthetic', features: {}, default_starting_cash: '250000.00' } } : undefined))
    openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New competition' }))
    const cash = await screen.findByLabelText(/^Starting cash/)
    await waitFor(() => expect(cash).toHaveAccessibleDescription('Leave empty to start with $250,000.00.'))
    expect(cash).toHaveAttribute('placeholder', '250000.00')
    await user.click(screen.getByLabelText(/^Name/))
    await user.paste('Spring cup')
    await user.type(screen.getByLabelText(/^First day/), '2024-01-02')
    await user.type(screen.getByLabelText(/^Last day/), '2024-03-28')
    const submit = screen.getByRole('button', { name: 'Create competition' })
    expect(submit).toBeEnabled()
    await user.type(cash, '0')
    expect(cash).toHaveAccessibleDescription(/Between \$1 and \$1 billion\./)
    expect(submit).toBeDisabled()
    await user.clear(cash)
    expect(submit).toBeEnabled()

    await user.click(screen.getByRole('switch', { name: /Customize trading rules/ }))
    await user.clear(screen.getByLabelText('Slippage'))
    expect(screen.getByText('Enter a number between 0 and 500.')).toBeInTheDocument()
    expect(submit).toBeDisabled()
    // The defaults are used again: what stands in the rules does not matter.
    await user.click(screen.getByRole('switch', { name: /Customize trading rules/ }))
    expect(submit).toBeEnabled()
  })

  it('does not claim that no competition was made when the answer is lost', async () => {
    const calls = server(makeCompetition(), (call) => {
      if (call.path === '/competitions' && call.method === 'POST') throw new TypeError('Failed to fetch')
      return undefined
    })
    openPage('/simulator/competitions')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New competition' }))
    await user.click(await screen.findByLabelText(/^Name/))
    await user.paste('Spring cup')
    await user.type(screen.getByLabelText(/^First day/), '2024-01-02')
    await user.type(screen.getByLabelText(/^Last day/), '2024-03-28')
    const asked = calls.filter((call) => call.method === 'GET' && call.path === '/competitions').length
    await user.click(screen.getByRole('button', { name: 'Create competition' }))
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('No answer from the simulator')
    expect(notice).toHaveTextContent('The competition may have been created. Look at the list of competitions before you try again. On its page you can make a new join code.')
    expect(calls.filter((call) => call.method === 'GET' && call.path === '/competitions').length).toBeGreaterThan(asked)
  })

  it('sends the window of a live competition as instants, read on the clocks of the user', async () => {
    const calls = server(makeCompetition(), (call) => (call.path === '/competitions' && call.method === 'POST' ? { status: 201, body: { ...makeCompetition({ market: 'live' }), join_code: null } } : undefined))
    renderRoutes(ROUTES, { path: '/simulator/competitions', preferences: { timeZone: 'America/New_York' } })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'New competition' }))
    await user.type(await screen.findByLabelText(/^Name/), 'Live cup')
    await user.click(screen.getByRole('radio', { name: 'Live' }))
    for (const [label, value] of [[/^Start(?!ing)/, '2027-01-04T09:30'], [/^End/, '2027-07-02T16:00']] as const) {
      const field = screen.getByLabelText(label)
      await user.clear(field)
      await user.type(field, value)
    }
    await user.click(screen.getByRole('button', { name: 'Create competition' }))
    await waitFor(() => expect(calls.some((call) => call.method === 'POST')).toBe(true))
    const body = calls.find((call) => call.method === 'POST')?.body
    expect(body).toMatchObject({ market: 'live', start_at: '2027-01-04T14:30:00.000Z', end_at: '2027-07-02T20:00:00.000Z' })
    expect(body).not.toHaveProperty('start')
  })
})

describe('the equity lines', () => {
  it('are named by rank and drawn by day', () => {
    const series = standingsSeries(STANDINGS)
    expect(series.map((item) => item.name)).toEqual(['1. Mia', '2. Alice (you)'])
    expect(series[0]?.data[1]).toEqual({ time: '2024-01-03', value: 101500 })
    // Somebody who joined in the evening of New York, when it is the next day in UTC.
    const joined = { entry: 0, points: [{ ts: '2024-01-03T02:00:00Z', equity: 100000 }, { ts: '2024-01-03T21:00:00Z', equity: 100100 }] }
    expect(standingsSeries({ ...STANDINGS, lines: [joined] })[0]?.data.map((point) => point.time)).toEqual(['2024-01-02', '2024-01-03'])
  })

  it('keep the time of day when an account has several points on one day', () => {
    const points = [{ ts: '2026-03-02T15:00:00Z', equity: 100000 }, { ts: '2026-03-02T16:00:00Z', equity: 100100 }]
    expect(standingsSeries({ ...STANDINGS, lines: [{ entry: 0, points }] })[0]?.data[0]?.time).toBe(Date.parse('2026-03-02T15:00:00Z') / 1000)
  })

  it('give the first colour to the user, and a free one to who is new among the leaders', () => {
    const first = assignSlots({}, ['member Zoe', 'me', 'member Ben'])
    expect(first).toEqual({ me: 0, 'member Ben': 1, 'member Zoe': 2 })
    expect(assignSlots(first, ['member Ben', 'member Zoe', 'me'])).toBe(first)
    expect(assignSlots(first, ['member Zoe', 'member Cleo', 'me'])).toEqual({ me: 0, 'member Cleo': 1, 'member Zoe': 2 })
  })

  it('keep their colours when the ranks change', async () => {
    const [mia, alice, zoe] = STANDINGS.entries as [CompetitionStanding, CompetitionStanding, CompetitionStanding]
    const [ofMia, ofAlice] = STANDINGS.lines as [CompetitionStandings['lines'][number], CompetitionStandings['lines'][number]]
    const swapped = { ...STANDINGS, entries: [{ ...alice, rank: 1 }, { ...mia, rank: 2 }, zoe], lines: [{ ...ofAlice, entry: 0 }, { ...ofMia, entry: 1 }] }
    function Page() {
      const [data, setData] = useState(STANDINGS)
      const query = { data, isPending: false, error: null } as unknown as ReturnType<typeof useCompetitionStandings>
      return (
        <>
          <button type="button" onClick={() => setData(swapped)}>Swap</button>
          <CompetitionStandingsView competition={makeCompetition()} query={query} />
        </>
      )
    }
    renderRoutes([{ path: '/', element: <Page /> }])
    const colour = (name: string) => within(screen.getByRole('list', { name: 'Legend' })).getByText(name).parentElement?.querySelector<HTMLElement>('[aria-hidden]')?.style.background
    const before = [colour('1. Mia'), colour('2. Alice (you)')]
    expect(new Set(before.filter(Boolean)).size).toBe(2)
    await userEvent.click(screen.getByRole('button', { name: 'Swap' }))
    expect([colour('2. Mia'), colour('1. Alice (you)')]).toEqual(before)
  })

  it('are shown when a member is called like the second of two others', () => {
    const [mia, , zoe] = STANDINGS.entries as [CompetitionStanding, CompetitionStanding, CompetitionStanding]
    const [line] = STANDINGS.lines as [CompetitionStandings['lines'][number]]
    const names = ['Mia', 'Mia', 'Mia 2']
    const data = { ...STANDINGS, entries: [...names.map((name, index) => ({ ...mia, name, rank: index + 1 })), zoe], lines: names.map((_, entry) => ({ ...line, entry })) }
    const query = { data, isPending: false, error: null } as unknown as ReturnType<typeof useCompetitionStandings>
    renderRoutes([{ path: '/', element: <CompetitionStandingsView competition={makeCompetition()} query={query} /> }])
    const legend = within(screen.getByRole('list', { name: 'Legend' }))
    const colours = ['1. Mia', '2. Mia', '3. Mia 2'].map((name) => legend.getByText(name).parentElement?.querySelector<HTMLElement>('[aria-hidden]')?.style.background)
    expect(new Set(colours.filter(Boolean)).size).toBe(3)
  })

  it('tell two members of the same name apart', () => {
    const [mia, , zoe] = STANDINGS.entries as [CompetitionStanding, CompetitionStanding, CompetitionStanding]
    const twins = { ...STANDINGS, entries: [mia, { ...mia, rank: 2 }, zoe] }
    expect(new Set(standingsSeries(twins).map((item) => item.id)).size).toBe(2)
  })
})

it('sends whoever has no account in a competition to the competition, not to the accounts', () => {
  const props = { title: 'No account yet', description: 'Create one.' }
  const page = renderRoutes([{ path: '/', element: <NoAccount world={makeWorld({ name: 'Spring cup', competition_id: 5 })} {...props} /> }])
  expect(screen.getByText('No open account in Spring cup')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Open the competition' })).toHaveAttribute('href', '/simulator/competitions/5')
  page.unmount()
  renderRoutes([{ path: '/', element: <NoAccount world={makeWorld()} {...props} /> }])
  expect(screen.getByRole('link', { name: 'Create an account' })).toHaveAttribute('href', '/simulator/accounts')
})

it('reads a list of symbols', () => {
  expect(parseSymbols(' aapl, MSFT;msft\nspy ')).toEqual(['AAPL', 'MSFT', 'SPY'])
  expect(parseSymbols('  ')).toEqual([])
})
