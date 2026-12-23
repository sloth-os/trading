import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { renderRoutes, renderWithProviders } from '@/test/render'

import { againstLuck } from '../backtests/TriesCard'
import { NewOptimizationPage } from './NewOptimizationPage'
import { DEFAULT_SEARCH, toOptimizationConfig, validateSearch } from './search'
import type { OptimizationPlan, WalkForwardFigures, WalkForwardReport, WalkForwardWindow } from './types'
import { PlanSummary } from './ValidationFields'
import { movementOf, parameterSteps, verdictOf } from './walkForward'
import { WalkForwardResult } from './WalkForwardResult'

afterEach(() => vi.unstubAllGlobals())

const stats = (total_return: number, trades: number) => ({ total_return, cagr: total_return, volatility: 0.1, sharpe: 1, sortino: 1, calmar: 1, profit_factor: 1.5, max_drawdown: -0.05, trades, win_rate: 0.5 })

function window(month: number, overrides: Partial<WalkForwardWindow> = {}): WalkForwardWindow {
  const day = (offset: number, date: string) => `2024-${String(month + offset).padStart(2, '0')}-${date}`
  return {
    train_start: day(-1, '02'),
    train_end: day(-1, '28'),
    test_start: day(0, '01'),
    test_end: day(0, '28'),
    train_bars: 252,
    test_bars: 63,
    partial: false,
    params: { fast: 10 },
    chosen: true,
    valid_trials: 9,
    in_sample_objective: 1.8,
    out_of_sample_objective: 0.7,
    in_sample: stats(0.2, 14),
    out_of_sample: stats(0.03, 4),
    benchmark_return: 0.02,
    ...overrides,
  }
}

const windows = [window(2, { params: null, chosen: false, in_sample: null, in_sample_objective: null }), window(3), window(4, { params: { fast: 10 }, chosen: false, in_sample: null }), window(5, { params: { fast: 25 }, partial: true, test_bars: 40 })]
const figures: WalkForwardFigures = {
  windows: 4,
  trials_per_window: 9,
  train_bars: 252,
  test_bars: 63,
  anchored: false,
  unused_bars: 0,
  efficiency: 0.62,
  stability: 0.8,
  in_sample_annual_return: 0.2,
  out_of_sample_annual_return: 0.124,
  total_return: 0.09,
  benchmark_return: 0.07,
  sharpe: 0.9,
  max_drawdown: -0.08,
  trades: 12,
}
const DAY = 86_400
const T0 = Date.UTC(2024, 0, 31) / 1000
const report: WalkForwardReport = {
  windows,
  parameters: [{ name: 'fast', low: 5, high: 25, values: [null, 10, null, 25], changes: 1, stability: 0.25 }],
  metrics: {},
  curve: { t: [T0, T0 + 31 * DAY, T0 + 60 * DAY], equity: [50_000, 51_000, 54_500], drawdown: [0, 0, 0], benchmark: [50_000, 50_500, 53_500] },
}

describe('the walk-forward report', () => {
  it('puts the verdict, the joined curve, the windows and the parameter paths on the page', async () => {
    const onApplyBest = vi.fn()
    renderWithProviders(<WalkForwardResult summary={{ objective: 'sharpe', best_params: { fast: 25 }, warnings: ['Only 4 window(s)'], walk_forward: figures }} report={report} benchmark="SPY" onApplyBest={onApplyBest} />)
    expect(screen.getByText('A good part of the return carried over to unseen data')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Key figures' })).toHaveTextContent(/Walk-forward efficiency62%/)
    expect(screen.getByRole('list', { name: 'Optimization warnings' })).toHaveTextContent('Only 4 window(s)')

    const curve = screen.getByRole('figure', { name: /Unseen data only/ })
    expect(within(curve).getByRole('list', { name: 'Legend' })).toHaveTextContent(/Strategy.*SPY/)
    expect(curve).toHaveTextContent('109.0')

    const rows = within(screen.getByRole('table', { name: 'Windows of the walk-forward analysis' })).getAllByRole('row').slice(1)
    expect(rows).toHaveLength(4)
    expect(rows[0]).toHaveTextContent('In cash')
    expect(rows[1]).toHaveTextContent(/Mar 1, 2024 to Mar 28, 2024.*fast = 10/)
    expect(rows[1]).toHaveTextContent('+20.00%')
    expect(rows[1]).toHaveTextContent('+3.00%')
    expect(rows[2]).toHaveTextContent('Kept')
    expect(rows[3]).toHaveTextContent('Shorter')

    expect(screen.getByRole('figure', { name: /Path of fast/ })).toHaveTextContent('Searched from 5 to 25. Changed 1 of 1 times.')
    await userEvent.setup().click(screen.getByRole('button', { name: 'Apply the last window’s parameters' }))
    expect(onApplyBest).toHaveBeenCalledOnce()
  })

  it('gives the reason instead of a yearly return and an efficiency from a handful of sessions', () => {
    renderWithProviders(<WalkForwardResult summary={{ objective: 'sharpe', best_params: null, warnings: [], walk_forward: { ...figures, efficiency: null, out_of_sample_annual_return: null } }} report={report} benchmark="SPY" onApplyBest={vi.fn()} />)
    expect(screen.getByText('Too few unseen sessions for a verdict')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Key figures' })).getAllByText(/Too few unseen sessions to project a yearly return/)).toHaveLength(2)
  })

  it('draws a parameter as steps over the test parts and leaves out the time in cash', () => {
    const sessions = ['2024-01-31', '2024-02-10', '2024-03-01', '2024-03-28', '2024-04-01', '2024-05-01', '2024-05-28'].map((day) => Date.parse(day) / 1000)
    expect(parameterSteps(sessions, windows, 'fast')).toEqual([
      { time: '2024-03-01', value: 10 },
      { time: '2024-03-28', value: 10 },
      { time: '2024-04-01', value: 10 },
      { time: '2024-05-01', value: 25 },
      { time: '2024-05-28', value: 25 },
    ])
    // The curve starts with the close before the first test part, when nothing was chosen yet.
    expect(parameterSteps(['2024-02-29', '2024-03-01'].map((day) => Date.parse(day) / 1000), windows.slice(1), 'fast')).toEqual([{ time: '2024-03-01', value: 10 }])
    expect(movementOf({ name: 'n', low: 1, high: 3, values: [2, 2, 2], changes: 0, stability: 1 })).toContain('The same value every time.')
    expect(movementOf({ name: 'n', low: 1, high: 3, values: [null, 2], changes: 0, stability: null })).toBe('Chosen fewer than two times.')
  })

  it('judges what carried over in words', () => {
    const long = { ...figures, windows: 8, trades: 60 }
    const tries = (sharpe: number) => ({ own: 49, earlier: 0, total: 49, origin: '', luck: { days: 504, sharpe, lucky_sharpe: 1.6, spread: 'search' as const } })
    expect(verdictOf(long, againstLuck(tries(1.9)))).toMatchObject({ tone: 'success', text: expect.stringContaining('1.90, is also better than the 1.60 that luck alone') as string })
    // One verdict on the page: the card "Skill or luck?" calls the same result no evidence of skill.
    expect(verdictOf(long, againstLuck(tries(0.46)))).toMatchObject({ tone: 'info', text: expect.stringContaining('0.46, is no better than the 1.60 that luck alone would give the best of 49 tries, so it is no evidence of skill.') as string })
    expect(verdictOf(long, null).tone).toBe('info')
    expect(verdictOf(figures, null)).toMatchObject({ tone: 'info', text: expect.stringContaining('With 4 windows and 12 closed trades this can still be luck.') as string })
    expect(verdictOf({ ...figures, efficiency: 0.3, out_of_sample_annual_return: 0.06 }, null).title).toBe('Most of the return was lost on unseen data')
    expect(verdictOf({ ...figures, efficiency: -0.2, out_of_sample_annual_return: -0.04 }, null).title).toBe('Nothing carried over to unseen data')
    expect(verdictOf({ ...figures, efficiency: null, in_sample_annual_return: -0.1 }, null).title).toBe('The strategy did not work even in training')
    expect(verdictOf({ ...figures, efficiency: null, in_sample_annual_return: null }, null).title).toBe('No parameter set could be chosen')
    expect(verdictOf({ ...figures, efficiency: null, out_of_sample_annual_return: null }, null).title).toBe('Too few unseen sessions for a verdict')
  })
})

describe('the walk-forward form', () => {
  const backtest = { start: '2020-01-01' } as Parameters<typeof toOptimizationConfig>[1]

  it('sends the windows or the held-out share, never both, and checks only what is shown', () => {
    expect(toOptimizationConfig(DEFAULT_SEARCH, backtest)).toMatchObject({ oos_fraction: 0.3 })
    expect(toOptimizationConfig(DEFAULT_SEARCH, backtest)).not.toHaveProperty('walk_forward')
    const chosen = { ...DEFAULT_SEARCH, validation: 'walk_forward' as const, windowStart: 'anchored' as const, oosPct: '99' }
    expect(toOptimizationConfig(chosen, backtest)).toMatchObject({ oos_fraction: 0, walk_forward: { train_bars: 252, test_bars: 63, anchored: true } })
    expect(validateSearch(chosen)).not.toHaveProperty('oosPct')
    expect(validateSearch({ ...chosen, trainBars: '20', testBars: '' })).toMatchObject({ trainBars: 'Between 60 and 5,000 sessions.', testBars: 'Between 20 and 2,500 sessions.' })
  })

  it('explains an analysis that is too large or too short', () => {
    const plan: OptimizationPlan = { sessions: 700, windows: 7, trials_per_window: 1000, runs: 7000, max_runs: 5000, unused_sessions: 0, problem: 'walk_forward_too_large', message: '7 windows with 1000 parameter sets' }
    const { rerender } = renderWithProviders(<PlanSummary plan={plan} counting={false} error={null} />)
    expect(screen.getByText('Too many backtests')).toBeInTheDocument()
    expect(screen.getByText('7 windows with 1000 parameter sets')).toBeInTheDocument()
    rerender(<PlanSummary plan={{ ...plan, windows: 3, runs: 27, trials_per_window: 9, unused_sessions: 12, problem: '' }} counting={false} error={null} />)
    expect(screen.getByText(/The last 12 sessions are too few.*Fewer than five windows/)).toBeInTheDocument()
  })

  it('shows windows and backtests while typing and starts the analysis', async () => {
    const spec = { name: 'Trend', universe: ['AAPL'], params: { fast: { value: 10, type: 'int', min: 5, max: 15, step: 5 } } }
    const strategy = { id: 1, name: 'Trend', description: '', archived: false, version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec }
    const calls = mockApi((call) => {
      if (call.path === '/strategies') return { body: { items: [strategy], next_cursor: null } }
      if (call.path === '/strategies/1') return { body: strategy }
      if (call.path === '/strategies/1/versions') return { body: { items: [], next_cursor: null } }
      if (call.path === '/optimizations/plan') {
        const test = (call.body as { config: { walk_forward: { test_bars: number } } }).config.walk_forward.test_bars
        const count = Math.floor(504 / test)
        return { body: { sessions: 756, windows: count, trials_per_window: 3, runs: count * 3, max_runs: 5000, unused_sessions: 0, problem: '', message: '' } }
      }
      if (call.path === '/optimizations') return { status: 202, body: { id: 77 } }
      return undefined
    })
    renderRoutes(
      [
        { path: '/new', element: <NewOptimizationPage /> },
        { path: '/backtests/optimizations/:id', element: <p>started</p> },
      ],
      { path: '/new?strategy=1' },
    )
    const user = userEvent.setup()
    await screen.findByLabelText('Minimum of fast')
    expect(calls.some((call) => call.path === '/optimizations/plan')).toBe(false)
    await user.click(screen.getByRole('radio', { name: /Walk-forward analysis/ }))
    expect(screen.queryByLabelText(/Held out for/)).not.toBeInTheDocument()
    const size = screen.getByRole('status', { name: 'Size of the analysis' })
    await waitFor(() => expect(size).toHaveTextContent('8 windows in 756 sessions, 3 parameter sets each: 24 backtests of at most 5,000.'))
    const test = screen.getByLabelText(/^Test part/)
    await user.clear(test)
    await user.type(test, '126')
    await waitFor(() => expect(size).toHaveTextContent(/^4 windows .* 12 backtests/))

    await user.click(screen.getByRole('button', { name: 'Run optimization' }))
    expect(await screen.findByText('started')).toBeInTheDocument()
    const sent = calls.find((call) => call.method === 'POST' && call.path === '/optimizations')?.body as { config: object }
    expect(sent.config).toMatchObject({ walk_forward: { train_bars: 252, test_bars: 126, anchored: false }, params: { fast: { min: 5, max: 15, step: 5 } } })
  })
})
