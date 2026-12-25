import { screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { equityPoints } from '../dashboard/DashboardPage'
import { makeAccount, mockApi } from '../trade/testing'
import type { Habits, LeaderboardEntry, Performance } from '../trade/types'
import { LeaderboardPage } from './LeaderboardPage'
import { drawdownSeries, PerformancePage, performanceSeries } from './PerformancePage'

afterEach(() => vi.unstubAllGlobals())

const entry = (overrides: Partial<LeaderboardEntry>): LeaderboardEntry => ({
  rank: 1, account_id: 1, account_name: 'Main', trader: 'Mia', return_pct: 0.04, max_drawdown: -0.01, sharpe: null, sessions: 6, age_sessions: 6, attempts: 1, since_ts: '2026-01-02T21:00:00Z', is_mine: false, ...overrides,
})

const METRICS = { periods: 14, total_return: 0.03, cagr: null, volatility: null, sharpe: null, sortino: null, max_drawdown: -0.01, best_period: 0.01, worst_period: -0.01 }

const HABITS: Habits = {
  account_id: 12, minimum: 20, since_ts: '2026-01-05T15:00:00Z', complete: true, executions: 7, closed: 3, winners: 2, losers: 1, open_winners: 0, open_losers: 1, largest: { symbol: 'AAPL', value: '2500.00', share: 0.25 },
  traded_value: '12000.00', costs: '6.00', turnover: null, costs_pct: null, winners_held_days: null, losers_held_days: null, gains_realized: null, losses_realized: null,
}

async function openHabits(habits: Habits, timeZone = 'UTC'): Promise<(label: string) => HTMLElement> {
  const account = makeAccount()
  mockApi((call) => (call.path === `/accounts/${account.id}/habits` ? { body: habits } : call.path === `/accounts/${account.id}/performance` ? { body: { account_id: 12, start_ts: null, end_ts: null, start_equity: null, end_equity: null, net_flow: 0, metrics: METRICS, trades: { closed: 0, open: 0, wins: 0, losses: 0, win_rate: null, profit_factor: null, average_win: null, average_loss: null, average_holding_days: null }, benchmark: null, timestamps: [], curve: [] } } : undefined))
  renderRoutes([{ path: '/simulator/performance', element: <StaticSelectionProvider value={{ accountId: account.id, account }}><PerformancePage /></StaticSelectionProvider> }], { path: '/simulator/performance', preferences: { timeZone } })
  await screen.findByText('Largest position now')
  return (label) => screen.getByText(label).closest('div') as HTMLElement
}

describe('habits', () => {
  it('are counts and sums below twenty closed round trips, with the reason for each dash', async () => {
    const row = await openHabits(HABITS)
    expect(row('Largest position now')).toHaveTextContent('AAPL, $2,500.00 (25.0% of equity)')
    expect(row('Closed round trips')).toHaveTextContent('3 (2 with a gain, 1 with a loss)')
    expect(row('Commissions and slippage')).toHaveTextContent('$6.00')
    expect(screen.getAllByTitle('Given from 20 closed round trips on; there are 3 so far.')).toHaveLength(6)
  })

  it('give the figures from twenty on, but no share that rests on fewer winners or losers', async () => {
    const row = await openHabits({ ...HABITS, complete: false, executions: 5000, closed: 30, winners: 25, losers: 5, turnover: 3.21, costs_pct: 0.0123, winners_held_days: 0.25, losers_held_days: 12, gains_realized: 0.875 })
    expect(row('Turnover')).toHaveTextContent('3.2 times')
    expect(row('Winners held for')).toHaveTextContent('6.0 hours')
    expect(row('Losers held for')).toHaveTextContent('12.0 days')
    expect(row('Share of gains realized')).toHaveTextContent('87.5%')
    expect(within(row('Share of losses realized')).getByTitle('Given from 20 losers on; there are 6 so far.')).toBeInTheDocument()
    expect(screen.getByText(/Measured from the newest 5,000 fills/)).toBeInTheDocument()
  })
})

it('tells next to a result how many attempts the trader has made', async () => {
  mockApi((call) =>
    call.path === '/leaderboard'
      ? { body: { period: 'all', min_sessions: 5, generated_at: '2026-01-12T21:00:00Z', pending_account_ids: [], entries: [entry({ attempts: 12 }), entry({ rank: 2, account_id: 2, trader: 'Ben' })] } }
      : undefined,
  )
  renderRoutes([{ path: '/simulator/leaderboard', element: <LeaderboardPage /> }], { path: '/simulator/leaderboard' })
  const [mia, ben] = await Promise.all(['Mia', 'Ben'].map(async (name) => (await screen.findByText(name)).closest('tr') as HTMLElement))
  expect(within(mia!).getByText('12 attempts')).toBeInTheDocument() // the line for narrow tables
  expect(within(mia!).getByText('12')).toBeInTheDocument()
  expect(within(ben!).queryByText(/attempts/)).not.toBeInTheDocument()
  expect(screen.getByText(/“Attempts” counts every record that a trader has begun here, with all accounts/)).toBeInTheDocument()
})

describe('ratios of a short history', () => {
  it('shows a dash with the reason in the leaderboard, and the rule under the table', async () => {
    mockApi((call) =>
      call.path === '/leaderboard'
        ? { body: { period: 'all', min_sessions: 5, generated_at: '2026-01-12T21:00:00Z', pending_account_ids: [], entries: [entry({}), entry({ rank: 2, account_id: 2, trader: 'Ben', sessions: 60, sharpe: 1.234 })] } }
        : undefined,
    )
    renderRoutes([{ path: '/simulator/leaderboard', element: <LeaderboardPage /> }], { path: '/simulator/leaderboard' })
    const young = (await screen.findByText('Mia')).closest('tr') as HTMLElement
    expect(within(young).getByTitle('Given from 20 daily returns on; there are 6 so far.')).toHaveTextContent('—')
    // On a phone, where the drawdown has no column, it stands below the return.
    expect(within(young).getByText(/^Drawdown/).closest('td')).toHaveTextContent(/^.*\+4\.00%.*Drawdown.*−1\.00%/)
    expect(within(screen.getByText('Ben').closest('tr') as HTMLElement).getByText('1.23')).toBeInTheDocument()
    expect(screen.getByText(/20 in the period for a Sharpe ratio/)).toBeInTheDocument()
  })

  it('says on the performance page why Sharpe, Sortino, volatility and beta are missing', async () => {
    const account = makeAccount()
    const report: Performance = {
      account_id: account.id, start_ts: '2026-01-02T21:00:00Z', end_ts: '2026-01-23T21:00:00Z', start_equity: 100000, end_equity: 103000, net_flow: 0, metrics: METRICS,
      trades: { closed: 1, open: 1, wins: 1, losses: 0, win_rate: null, profit_factor: null, average_win: null, average_loss: null, average_holding_days: null },
      benchmark: { symbol: 'SPY', metrics: METRICS, excess_return: 0, beta: null, correlation: null, curve: [1, 1.03] }, timestamps: ['2026-01-02T21:00:00Z', '2026-01-23T21:00:00Z'], curve: [1, 1.03],
    }
    mockApi((call) => (call.path === `/accounts/${account.id}/performance` ? { body: report } : undefined))
    renderRoutes([{ path: '/simulator/performance', element: <StaticSelectionProvider value={{ accountId: account.id, account }}><PerformancePage /></StaticSelectionProvider> }], { path: '/simulator/performance' })
    expect(await screen.findByText('Also Sortino and volatility. Given from 20 daily returns on; there are 14 so far.')).toBeInTheDocument()
    expect(screen.getAllByTitle('Given from 20 daily returns on; there are 14 so far.')).toHaveLength(2)
    expect(screen.getAllByTitle('Given from 20 closed round trips on; there is 1 so far.')).toHaveLength(2) // win rate and profit factor
  })
})

describe('the day of a session', () => {
  // Evening in New York is the next day in UTC, and the close of the exchange is the next morning in Tokyo.
  const EVENING = '2024-03-01T01:30:00Z'
  const REPORT: Performance = {
    account_id: 12, start_ts: '2024-03-01T21:00:00Z', end_ts: '2024-03-25T20:00:00Z', start_equity: 100000, end_equity: 103000, net_flow: 0, metrics: METRICS,
    trades: { closed: 0, open: 0, wins: 0, losses: 0, win_rate: null, profit_factor: null, average_win: null, average_loss: null, average_holding_days: null },
    benchmark: null, timestamps: ['2024-03-01T21:00:00Z', '2024-03-25T20:00:00Z'], curve: [1, 1.03],
  }
  const tokyo = { preferences: { timeZone: 'Asia/Tokyo' } }

  it('is that of the exchange in the report, wherever its reader is', async () => {
    const account = makeAccount()
    mockApi((call) => (call.path === `/accounts/${account.id}/performance` ? { body: REPORT } : undefined))
    renderRoutes([{ path: '/', element: <StaticSelectionProvider value={{ accountId: account.id, account }}><PerformancePage /></StaticSelectionProvider> }], tokyo)
    await waitFor(() => expect(screen.getByText(/Returns are time-weighted/)).toHaveTextContent('from Mar 1, 2024 to Mar 25, 2024'))
  })

  it('is that of the exchange in the leaderboard and under the habits', async () => {
    mockApi((call) => (call.path === '/leaderboard' ? { body: { period: 'all', min_sessions: 5, generated_at: '2024-03-26T21:00:00Z', pending_account_ids: [], entries: [entry({ since_ts: '2024-03-01T21:00:00Z' })] } } : undefined))
    const board = renderRoutes([{ path: '/', element: <LeaderboardPage /> }], tokyo)
    expect(await screen.findByText('Mar 1, 2024')).toBeInTheDocument()
    board.unmount()

    await openHabits({ ...HABITS, complete: false, since_ts: '2024-03-04T20:59:00Z' }, 'Asia/Tokyo')
    expect(screen.getByText(/Measured from the newest/)).toHaveTextContent('since Mar 4, 2024.')
  })

  it('is the same on the charts, so that a value recorded in the evening does not move to the next day', () => {
    const timestamps = [EVENING, '2024-03-01T21:00:00Z']
    const days = ['2024-02-29', '2024-03-01']
    expect(performanceSeries({ ...REPORT, timestamps }, 'Main')[0]?.data.map((point) => point.time)).toEqual(days)
    expect(drawdownSeries({ ...REPORT, timestamps }).map((point) => point.time)).toEqual(days)
    expect(equityPoints(timestamps.map((ts) => ({ ts, kind: 'eod', equity: 1, cash: 1, long_value: 0, short_value: 0, net_flow: 0 }))).map((point) => point.time)).toEqual(days)
  })
})
