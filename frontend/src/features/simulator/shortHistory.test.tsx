import { screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { makeAccount, mockApi } from '../trade/testing'
import type { LeaderboardEntry, Performance } from '../trade/types'
import { LeaderboardPage } from './LeaderboardPage'
import { PerformancePage } from './PerformancePage'

afterEach(() => vi.unstubAllGlobals())

const entry = (overrides: Partial<LeaderboardEntry>): LeaderboardEntry => ({
  rank: 1, account_id: 1, account_name: 'Main', trader: 'Mia', return_pct: 0.04, max_drawdown: -0.01, sharpe: null, sessions: 6, age_sessions: 6, reset_count: 0, since_ts: '2026-01-02T21:00:00Z', is_mine: false, ...overrides,
})

const METRICS = { periods: 14, total_return: 0.03, cagr: null, volatility: null, sharpe: null, sortino: null, max_drawdown: -0.01, best_period: 0.01, worst_period: -0.01 }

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
    expect(within(screen.getByText('Ben').closest('tr') as HTMLElement).getByText('1.23')).toBeInTheDocument()
    expect(screen.getByText(/20 in the period for a Sharpe ratio/)).toBeInTheDocument()
  })

  it('says on the performance page why Sharpe, Sortino, volatility and beta are missing', async () => {
    const account = makeAccount()
    const report: Performance = {
      account_id: account.id, start_ts: '2026-01-02T21:00:00Z', end_ts: '2026-01-23T21:00:00Z', start_equity: 100000, end_equity: 103000, net_flow: 0, metrics: METRICS,
      trades: { closed: 0, open: 1, wins: 0, losses: 0, win_rate: null, profit_factor: null, average_win: null, average_loss: null, average_holding_days: null },
      benchmark: { symbol: 'SPY', metrics: METRICS, excess_return: 0, beta: null, correlation: null, curve: [1, 1.03] }, timestamps: ['2026-01-02T21:00:00Z', '2026-01-23T21:00:00Z'], curve: [1, 1.03],
    }
    mockApi((call) => (call.path === `/accounts/${account.id}/performance` ? { body: report } : undefined))
    renderRoutes([{ path: '/simulator/performance', element: <StaticSelectionProvider value={{ accountId: account.id, account }}><PerformancePage /></StaticSelectionProvider> }], { path: '/simulator/performance' })
    expect(await screen.findByText('Sharpe, Sortino and volatility: Given from 20 daily returns on; there are 14 so far.')).toBeInTheDocument()
    expect(screen.getAllByTitle('Given from 20 daily returns on; there are 14 so far.')).toHaveLength(2)
  })
})
