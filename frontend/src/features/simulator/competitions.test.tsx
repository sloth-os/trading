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

function server(competition: Competition, extra?: (call: MockCall) => MockReply, world = makeWorld({ owned: false, can_control: competition.can_manage, competition_id: competition.id })) {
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

  it('asks an outsider neither for the world nor for the standings, and explains the look-ahead of real history', async () => {
    const calls = server(makeCompetition({ visibility: 'public', market: 'history', state: 'scheduled', is_member: false, account_id: null }))
    openPage()
    expect(await screen.findByRole('button', { name: 'Join' })).toBeEnabled()
    expect(screen.getByText('The standings are visible to those who take part.')).toBeInTheDocument()
    expect(screen.getByText(/Real history is public/)).toBeInTheDocument()
    expect(calls.map((call) => call.path)).not.toContain('/worlds/2')
    expect(calls.map((call) => call.path)).not.toContain('/competitions/5/standings')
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
      const running = makeCompetition({ state: 'settling', market })
      server(running, (call) => (finished && call.path === '/competitions/5' ? { body: { ...running, state: 'finished' } } : undefined))
      openPage()
      expect(await screen.findByText(/final standings are being made/)).toBeInTheDocument()
      expect(screen.queryByText(/about 20 minutes, until the closing prices are settled/) !== null).toBe(waits)
      finished = true
      await vi.advanceTimersByTimeAsync(seconds * 1_000 + 100)
      expect(await screen.findByText('The standings below are final.')).toBeInTheDocument()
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
    expect(screen.getByText('Lowest share price').closest('div')).toHaveTextContent('5.00')
    expect(screen.getByText('Trades needed for a rank').closest('div')).toHaveTextContent('3')
    expect(screen.getByText('Difference to the benchmark since joining')).toBeInTheDocument()
    expect(screen.getByText(/Read them before you join/)).toBeInTheDocument()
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
