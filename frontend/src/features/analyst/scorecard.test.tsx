import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { mockApi, type MockReply } from '@/features/trade/testing'
import { renderRoutes } from '@/test/render'

import type { Outcome, Scorecard } from './api'
import { OutcomesCard, wasRight } from './OutcomesCard'
import { bandLabel, readFilter, verdict } from './scorecard'
import { ScorecardPage } from './ScorecardPage'

afterEach(() => vi.unstubAllGlobals())

const band = (low: number, high: number, count = 0, right = 0, stated: number | null = null, actual: number | null = null) => ({ low, high, count, right, stated, actual })
const none = { count: 0, median_return: null, compared: 0, beat: 0, beat_share: null }

const CARD: Scorecard = {
  sessions: 21,
  analyses: 60,
  no_price: 2,
  other_prices: 0,
  open: 9,
  world_gone: 1,
  minimum: 20,
  summary: {
    measured: 48,
    symbols: 7,
    ratings: [
      { ...none, rating: 'strong_buy' },
      { rating: 'buy', count: 31, median_return: 0.012, compared: 30, beat: 12, beat_share: 0.4 },
      { rating: 'hold', count: 8, median_return: null, compared: 8, beat: 3, beat_share: null },
      { rating: 'sell', count: 9, median_return: null, compared: 9, beat: 5, beat_share: null },
      { ...none, rating: 'strong_sell' },
    ],
    direction: { count: 40, right: 22, right_share: 0.55, rises: 26, falls: 14, frequent: 'up', frequent_share: 0.65 },
    confidence: [band(0, 0.5), band(0.5, 0.6, 6, 3), band(0.6, 0.7, 34, 19, 0.66, 0.5588), band(0.7, 0.8), band(0.8, 1)],
  },
  models: [{ model: 'model-a', analyses: 60 }],
  worlds: [
    { id: 1, name: 'Live', kind: 'live', analyses: 20 },
    { id: 5, name: 'Spring 2020', kind: 'replay', analyses: 38 },
    { id: 6, name: '', kind: 'replay', analyses: 2 },
  ],
}

const show = (path = '/ai/analyst/scorecard') => renderRoutes([{ path: '/ai/analyst/scorecard', element: <ScorecardPage /> }, { path: '/ai/analyst', element: <p>Analyst</p> }], { path })

describe('the scorecard of the analyst', () => {
  it('holds the ratings against always saying the same, and names what it cannot count', async () => {
    mockApi((call) => (call.path === '/ai/analyses/scorecard' ? { body: CARD } : { body: { items: [] } }))
    show()
    expect(await screen.findByText(/named the right direction in 55% of 40 cases\. Whoever had always said “up” would have been right in 65% of the same cases, without reading a single report/)).toBeInTheDocument()
    const ratings = screen.getByRole('table', { name: 'Returns by rating' })
    const [, , buy, hold] = within(ratings).getAllByRole('row')
    expect(buy).toHaveTextContent(/Buy31.*\+1\.20%.*40%12 of 30/)
    expect(hold).toHaveTextContent('Given from 20 on; there are 8 so far.')
    expect(hold).toHaveTextContent('3 of 8')
    const left = screen.getByRole('list', { name: 'Analyses that are not measured' })
    expect(within(left).getAllByRole('listitem').map((item) => item.textContent?.split(' ')[0])).toEqual(['9', '2', '1'])
    expect(screen.getByText(/They are not independent/)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Key figures' })).toHaveTextContent(/Distinct symbols7/)
  })

  it('draws stated and actual confidence, with counts only below twenty, and as a table', async () => {
    mockApi((call) => (call.path === '/ai/analyses/scorecard' ? { body: CARD } : { body: { items: [] } }))
    show()
    const figure = await screen.findByRole('figure', { name: /Confidence: stated against actual/ })
    const rows = within(figure).getAllByTestId('confidence-band')
    expect(rows.map((row) => row.textContent)).toEqual(['50% to 60%6 cases3 of 6 right', '60% to 70%34 cases56% right, 66% stated'])
    await userEvent.setup().click(within(figure).getByRole('button', { name: 'Show data table' }))
    expect(within(figure).getByRole('table')).toHaveTextContent('60% to 70%341966%56%')
  })

  it('asks for the chosen horizon, model and world, and keeps the choice in the address', async () => {
    const calls = mockApi((call) => (call.path === '/ai/analyses/scorecard' ? { body: CARD } : { body: { items: [] } }))
    const { router } = show('/ai/analyst/scorecard?sessions=63&world=5')
    await screen.findByRole('table', { name: 'Returns by rating' })
    const asked = () => calls.filter((call) => call.path === '/ai/analyses/scorecard').map((call) => call.query.toString())
    expect(asked()).toEqual(['sessions=63&world_id=5'])
    const user = userEvent.setup()
    const worlds = screen.getByLabelText('World')
    expect(within(worlds).getAllByRole('option').map((option) => option.textContent)).toEqual(['All worlds', 'Live market', 'All replays', 'Spring 2020', 'Deleted replay 6'])
    await user.selectOptions(worlds, 'live')
    await user.selectOptions(screen.getByLabelText('Model'), 'model-a')
    await user.click(screen.getByRole('radio', { name: '5 sessions' }))
    await waitFor(() => expect(asked().at(-1)).toBe('sessions=5&model=model-a&world=live'))
    expect(router.state.location.search).toBe('?sessions=5&world=live&model=model-a')
  })

  it('does not show the figures of one choice under the name of the next', async () => {
    let answer: (reply: MockReply) => void = () => {}
    mockApi((call) => {
      if (call.path !== '/ai/analyses/scorecard') return { body: { items: [] } }
      return call.query.get('world') === 'live' ? new Promise<MockReply>((resolve) => { answer = resolve }) : { body: CARD }
    })
    show()
    await screen.findByRole('table', { name: 'Returns by rating' })
    await userEvent.setup().selectOptions(screen.getByLabelText('World'), 'live')
    expect(screen.queryByRole('region', { name: 'Key figures' })).not.toBeInTheDocument()
    expect(screen.getByLabelText('World')).toHaveValue('live')
    answer({ body: { ...CARD, summary: { ...CARD.summary, measured: 21, symbols: 3 } } })
    expect(await screen.findByRole('region', { name: 'Key figures' })).toHaveTextContent('Distinct symbols3')
  })

  it('shows counts only while there are fewer than twenty', async () => {
    const few: Scorecard = { ...CARD, summary: { ...CARD.summary, measured: 3, direction: { count: 3, right: 2, right_share: null, rises: 2, falls: 1, frequent: null, frequent_share: null } } }
    mockApi((call) => (call.path === '/ai/analyses/scorecard' ? { body: few } : { body: { items: [] } }))
    show()
    expect(await screen.findByText('Too few cases for a verdict')).toBeInTheDocument()
    expect(screen.getByText('2 of 3. Given from 20 on; there are 3 so far.')).toBeInTheDocument()
    expect(verdict(few)).toBeNull()
  })

  it('reads filters defensively and names the bands', () => {
    expect(readFilter(new URLSearchParams('sessions=7&world=-1'))).toEqual({ sessions: 21, model: '', world: 'all' })
    expect(readFilter(new URLSearchParams('sessions=5&world=12&model=m'))).toEqual({ sessions: 5, model: 'm', world: 12 })
    expect([bandLabel(band(0, 0.5)), bandLabel(band(0.8, 1))]).toEqual(['Below 50%', '80% and more'])
  })
})

describe('what happened after one analysis', () => {
  const outcome = (sessions: number, overrides: Partial<Outcome> = {}): Outcome => ({ sessions, status: 'done', entry_day: '2024-12-03', exit_day: '2024-12-09', entry_price: 102, exit_price: 110, symbol_return: 0.0784, benchmark_symbol: 'SPY', benchmark_return: 0.01, ...overrides })

  it('shows the returns that are in and why the others are not', () => {
    const missing = { symbol_return: null, benchmark_return: null, benchmark_symbol: '', entry_price: null, exit_price: null }
    renderRoutes([{ path: '/', element: <OutcomesCard symbol="AAA" rating="sell" outcomes={[outcome(5), outcome(21, { ...missing, status: 'no_price' }), outcome(63, { ...missing, status: 'open', exit_day: '2025-03-05' })]} /> }])
    const [, five, month, quarter] = screen.getAllByRole('row')
    expect(five).toHaveTextContent(/102\.00 on Dec 3, 2024.*110\.00 on Dec 9, 2024.*\+7\.84%.*\+1\.00%.*Wrong/)
    expect(month).toHaveTextContent('No price came')
    expect(quarter).toHaveTextContent('Due after the close of Mar 5, 2025')
    expect(screen.getByRole('columnheader', { name: 'SPY' })).toBeInTheDocument()
  })

  it('judges a direction and leaves "hold" alone', () => {
    expect([wasRight('strong_buy', 0.01), wasRight('sell', 0.01), wasRight('buy', 0), wasRight('hold', 0.5)]).toEqual([true, false, false, null])
  })
})
