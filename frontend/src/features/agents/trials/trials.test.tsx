import { cleanup, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockReply } from '../../trade/testing'
import { trainingText } from '../training'
import { TrialPage } from './TrialPage'
import { TrialsPage } from './Trials'
import { NewTrialPage } from './NewTrialPage'
import type { RepetitionDetail, Trial, TrialDetail, TrialPlan } from './api'
import { defaultTrialForm, toTrialInput, validateTrialForm } from './form'
import { allowanceText, comparisonSeries, comparisonText, differencesText, progressShare, progressText, tokensText, trialSeries } from './text'

afterEach(() => vi.unstubAllGlobals())

const USAGE = { runs: 6, input_tokens: 5000, output_tokens: 1000, cache_read_tokens: 0, cache_write_tokens: 0, reasoning_tokens: 0, total_tokens: 6000, estimated: false }
const REPETITION = (number: number, end: number, note = '') => ({ number, figures: { total_return: end - 1, max_drawdown: -0.02, trades: number, orders: number, closed_trades: 0, costs: 1.5, financing: 0, dividends: 0, end_equity: 10_000 * end }, curve: [1, 0.98, end], usage: USAGE, note, started_at: '2026-03-02T09:00:00Z', finished_at: '2026-03-02T09:01:00Z' })

function makeTrial(overrides: Partial<TrialDetail> = {}): TrialDetail {
  return {
    id: 7, agent_id: 5, agent_name: 'Momentum', status: 'done', error: '',
    provider: { id: 2, name: 'Mine', protocol: 'openai', demo: false }, model: 'model-x', training: { state: 'partly', until: '2024-06' },
    market: 'history', calendar: 'XNYS', first_session: '2024-06-03', last_session: '2024-06-04', sessions: 2, decide_every: 1, repetitions: 3, finished_repetitions: 3, failed_runs: 0, current_repetition: 0, current_session: 0,
    starting_cash: '10000.00', strategy: null,
    spreads: { total_return: { median: 0.02, low: -0.01, high: 0.05 }, max_drawdown: { median: -0.02, low: -0.02, high: -0.02 }, trades: { median: 2, low: 1, high: 3 }, costs: { median: 1.5, low: 1.5, high: 1.5 } },
    alternatives: [
      { key: 'benchmark', label: 'SPY', symbols: ['SPY'], total_return: 0.03, max_drawdown: 0, better: 1, note: '', curve: [1, 1.01, 1.03] },
      { key: 'equal_parts', label: 'Equal parts', symbols: ['AAPL'], total_return: null, max_drawdown: null, better: null, note: 'No prices for AAPL.', curve: null },
      { key: 'strategy', label: 'Half', symbols: ['SPY'], total_return: 0, max_drawdown: 0, better: 2, note: '', curve: [1, 1, 1] },
    ],
    usage: { ...USAGE, runs: 6 }, created_at: '2026-03-02T09:00:00Z', started_at: '2026-03-02T09:00:00Z', finished_at: '2026-03-02T09:05:00Z',
    instructions: 'Buy strength', config: { universe: { mode: 'list', symbols: ['AAPL'] } } as TrialDetail['config'], account_kind: 'cash', account_settings: {},
    days: ['2024-05-31', '2024-06-03', '2024-06-04'], median_curve: [1, 0.98, 1.02], results: [REPETITION(1, 0.99, 'Drawdown stop.'), REPETITION(2, 1.02), REPETITION(3, 1.05)],
    ...overrides,
  }
}

const PLAN: TrialPlan = {
  market: 'history', calendar: 'XNYS', first_session: '2024-06-03', last_session: '2024-08-30', sessions: 63, decide_every: 5, repetitions: 5, decisions: 13, runs: 65,
  tokens: { per_run: 200_000, total: 13_000_000, basis: 'budget', measured_runs: 0 }, allowance: { limit: 1_000_000, used: 250_000, remaining: 750_000, resets_at: '2026-03-03T00:00:00Z' },
  training: { state: 'unknown', until: null }, provider: { id: 2, name: 'Shared', protocol: 'openai', demo: false }, model: 'model-x', symbols: ['SYN-ALFA'], starting_cash: '10000.00', trades_directly: true,
}

describe('the sentences of a trial', () => {
  it('say what the estimate rests on and what is left of the allowance', () => {
    expect(tokensText(PLAN)).toMatch(/^At most 13,000,000 tokens: 65 runs of up to 200,000, the budget per run\./)
    expect(tokensText({ ...PLAN, tokens: { per_run: 4_000, total: 260_000, basis: 'measured', measured_runs: 1 } })).toBe('About 260,000 tokens: 65 runs of 4,000, the average of 1 finished run of this agent with the same model.')
    expect(allowanceText(PLAN)).toMatch(/750,000 of today’s 1,000,000 tokens are left\. That is less than the upper bound/)
    expect(allowanceText({ ...PLAN, allowance: null })).toBeNull()
    expect(allowanceText({ ...PLAN, allowance: { ...PLAN.allowance!, remaining: null } })).toMatch(/your allowance is not limited/)
    expect(allowanceText({ ...PLAN, allowance: { ...PLAN.allowance!, limit: 0, used: 0, remaining: 0 } })).toMatch(/the shared models are switched off for your account/)
  })

  it('name the training date in words', () => {
    expect(trainingText({ state: 'after', until: '2025-06' })).toContain('ends in June 2025')
    expect(trainingText({ state: 'unknown', until: null })).toContain('no training date was entered')
    expect(trainingText({ state: 'generated', until: null })).toBe('Generated market, unknown to every model.')
  })

  it('count the finished sessions of all repetitions as progress', () => {
    const running = makeTrial({ status: 'running', repetitions: 5, sessions: 60, finished_repetitions: 1, current_repetition: 2, current_session: 14 })
    expect(progressText(running)).toBe('Repetition 2 of 5, session 14 of 60')
    expect(progressShare(running)).toBeCloseTo(74 / 300)
    expect(progressText({ ...running, finished_repetitions: 5 })).toBe('Computing the alternatives')
  })

  it('compare two trials without calling anything proven', () => {
    const other = (low: number, high: number) => makeTrial({ id: 8, spreads: { ...makeTrial().spreads, total_return: { median: high, low, high } } })
    expect(comparisonText(makeTrial(), other(0.04, 0.2))).toMatch(/overlap: repeating either/)
    expect(comparisonText(makeTrial(), other(0.06, 0.2))).toMatch(/do not overlap\. That is a hint, not a proof/)
    expect(comparisonText(makeTrial(), makeTrial({ id: 8 }))).toBe('Both trials have the same median and the same range.')
  })

  it('name what else differs between two trials than the model and the instructions', () => {
    const other = (overrides: Partial<TrialDetail>) => differencesText(makeTrial({ account_settings: { costs: 1, margin: 2 } }), makeTrial({ id: 8, model: 'model-y', instructions: 'Sell', account_settings: { margin: 2, costs: 1 }, ...overrides }))
    expect(other({})).toBeNull()
    expect(other({ account_settings: { costs: 0, margin: 2 } })).toBe('These differ as well and can be the reason for a different result: the trading rules of the account, such as costs and margin.')
    expect(other({ account_kind: 'margin' })).toMatch(/trading rules of the account/)
    expect(other({ config: { universe: { mode: 'list', symbols: ['MSFT'] }, risk: { max_position_pct: 0.5 } } as TrialDetail['config'] })).toMatch(/: the symbols of the agent; its limits and budgets\.$/)
  })

  it('draw every repetition thin and keep the colour of an alternative when another one is missing', () => {
    const series = trialSeries(makeTrial())
    expect(series.map((item) => [item.id, item.slot, item.weight])).toEqual([['repetition-1', undefined, 'thin'], ['repetition-2', undefined, 'thin'], ['repetition-3', undefined, 'thin'], ['benchmark', 1, undefined], ['strategy', 3, undefined], ['median', 0, 'strong']])
    expect(series[0]?.data[2]?.value).toBeCloseTo(-0.01)
    const pair = comparisonSeries([makeTrial(), makeTrial({ id: 8 })])
    expect(pair).toHaveLength(6)
    expect(pair[0]?.data[2]?.value).toBeCloseTo(-0.01)
    expect(pair[1]?.data[2]?.value).toBeCloseTo(0.05)
  })
})

describe('the form of a trial', () => {
  const form = defaultTrialForm(['AAPL', 'SYN-ALFA'], new Date('2026-03-10T12:00:00Z'))

  it('starts complete and asks for what the chosen market needs', () => {
    expect(validateTrialForm(form, false, '2026-03-10')).toEqual({})
    expect(toTrialInput(form, null)).toEqual({ market: 'history', start: '2025-12-02', end: '2026-03-03', decide_every: 5, repetitions: 5 })
    const generated = { ...form, market: 'generated' as const }
    expect(toTrialInput(generated, null)).toEqual({ market: 'generated', sessions: 60, symbols: ['SYN-ALFA'], decide_every: 5, repetitions: 5 })
    expect(Object.keys(validateTrialForm({ ...generated, symbols: [], sessions: '1', repetitions: '11', decideEvery: '0', compare: true }, false))).toEqual(['repetitions', 'strategy', 'decideEvery', 'sessions', 'symbols'])
    expect(validateTrialForm({ ...form, end: '2026-03-10' }, false, '2026-03-10').end).toBe('The last day must be in the past.')
  })

  it('takes market, rhythm and cash from the other trial when the two are to be compared', () => {
    expect(toTrialInput({ ...form, decideEvery: 'x', compare: true, strategyId: 3 }, 7)).toEqual({ same_market_as_id: 7, repetitions: 5, strategy_id: 3, strategy_version: null })
    expect(validateTrialForm({ ...form, decideEvery: 'x' }, true)).toEqual({})
  })
})

const AGENT = { id: 5, account_id: 3, name: 'Momentum', provider_id: null, model: '', config: { universe: { mode: 'list', symbols: ['SYN-ALFA'] } } }

describe('Repeat and compare', () => {
  const open = (plan: () => MockReply, start: () => MockReply | Promise<MockReply> = () => ({ status: 202, body: makeTrial({ status: 'queued' }) }), { agent = AGENT as object, providers = [] as object[], search = [] as object[] } = {}) => {
    const calls = mockApi((call) => {
      if (call.path === '/agents/5') return { body: agent }
      if (call.path === '/llm/providers') return { body: providers }
      if (call.path === '/agents/5/trials/plan') return plan()
      if (call.path === '/agents/5/trials') return start()
      if (call.path === '/market/search') return { body: search }
      return undefined
    })
    const view = renderRoutes([{ path: '/ai/agents/:agentId/trials/new', element: <NewTrialPage /> }, { path: '/ai/agents/trials/:trialId', element: <p>The trial</p> }], { path: '/ai/agents/5/trials/new' })
    return { calls, view }
  }

  it('says what the trial takes before it starts', async () => {
    const { calls, view } = open(() => ({ body: PLAN }))
    const before = await screen.findByRole('list', { name: 'Before you start' })
    expect(before).toHaveTextContent('At most 13,000,000 tokens')
    expect(before).toHaveTextContent('750,000 of today’s 1,000,000 tokens are left')
    expect(before).toHaveTextContent('no training date was entered')
    expect(before).toHaveTextContent('In a trial it places them itself')
    expect(screen.getByText('65: 5 repetitions of 13')).toBeInTheDocument()
    expect(calls.some((call) => call.path === '/agents/5/trials')).toBe(false)
    await userEvent.setup().click(screen.getByRole('button', { name: 'Start the trial' }))
    await waitFor(() => expect(view.router.state.location.pathname).toBe('/ai/agents/trials/7'))
    // The provider that the estimate names, and no other one.
    expect(calls.find((call) => call.path === '/agents/5/trials')?.body).toMatchObject({ market: 'history', repetitions: 5, decide_every: 5, expected_provider_id: 2 })
  })

  it('does not start before it says which model gets the instructions', async () => {
    let answer = () => {}
    const { calls } = open(() => new Promise((resolve) => (answer = () => resolve({ body: PLAN }))) as unknown as ReturnType<typeof apiError>)
    const start = await screen.findByRole('button', { name: 'Start the trial' })
    await waitFor(() => expect(calls.some((call) => call.path === '/agents/5/trials/plan')).toBe(true))
    await userEvent.click(start)
    expect(calls.some((call) => call.path === '/agents/5/trials')).toBe(false)
    answer()
    expect(await screen.findByText('model-x (Shared)')).toBeInTheDocument()
    await userEvent.click(start)
    await waitFor(() => expect(calls.some((call) => call.path === '/agents/5/trials')).toBe(true))
  })

  it('names the new provider when the server refuses the one of the estimate', async () => {
    let plan = PLAN
    const { calls } = open(() => ({ body: plan }), () => apiError(409, 'provider_changed', 'By now Mine would answer, not the model provider named before. Nothing was sent.'))
    await screen.findByText('model-x (Shared)')
    plan = { ...PLAN, provider: { ...PLAN.provider, id: 4, name: 'Mine' } }
    await userEvent.click(screen.getByRole('button', { name: 'Start the trial' }))
    expect(await screen.findByText(/Nothing was sent\./)).toBeInTheDocument()
    expect(await screen.findByText('model-x (Mine)')).toBeInTheDocument()
    expect(calls.filter((call) => call.path === '/agents/5/trials')).toHaveLength(1)
  })

  it('takes the marked match with Enter for a generated market', async () => {
    open(() => ({ body: PLAN }), undefined, { search: [{ symbol: 'SYN-BYTE', name: 'Byte Systems', exchange: 'SYN', asset_class: 'synthetic', currency: 'USD' }] })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('radio', { name: /^Generated/ }))
    await user.type(screen.getByRole('combobox', { name: /^Generated symbols/ }), 'byte{Enter}')
    const chosen = within(screen.getByRole('list', { name: 'Symbols of the trial' }))
    await waitFor(() => expect(chosen.getAllByRole('listitem').map((item) => item.textContent)).toEqual(['SYN-ALFA', 'SYN-BYTE']))
  })

  it('leads to the list when nobody knows whether the trial was started', async () => {
    open(() => ({ body: PLAN }), () => Promise.reject(new TypeError('Failed to fetch')))
    await screen.findByText('model-x (Shared)')
    await userEvent.click(screen.getByRole('button', { name: 'Start the trial' }))
    expect(await screen.findByText('No answer from the server. The trial may have been started. Look at the trials of the agent before you start it again.')).toBeVisible()
  })

  it('says why another provider than that of the agent gets the instructions', async () => {
    const own = { demo: false, system: false, is_default: false, default_model: 'model-x', models: [] }
    const { calls } = open(() => ({ body: { ...PLAN, provider: { ...PLAN.provider, id: 4, name: 'Mine' } } }), undefined, {
      agent: { ...AGENT, provider_id: 3 },
      providers: [{ ...own, id: 3, name: 'Work endpoint', enabled: false }, { ...own, id: 4, name: 'Mine', enabled: true, is_default: true }],
    })
    expect(await screen.findByText(/“Work endpoint” is disabled: Mine answers instead\./)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Choose another one' })).toHaveAttribute('href', '/ai/agents/5/edit')
    expect(await screen.findByText('model-x (Mine)')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Start the trial' }))
    await waitFor(() => expect(calls.find((call) => call.path === '/agents/5/trials')?.body).toMatchObject({ expected_provider_id: 4 }))
  })

  it('leads to the first field that is wrong and stays usable', async () => {
    open(() => ({ body: PLAN }))
    const repetitions = await screen.findByLabelText('Repetitions')
    await userEvent.clear(screen.getByLabelText(/A decision every/))
    await userEvent.clear(repetitions)
    await userEvent.click(screen.getByRole('button', { name: 'Start the trial' }))
    expect(repetitions).toHaveFocus()
    expect(repetitions).toHaveAccessibleDescription(/A whole number from 2 to 10\./)
    expect(screen.getByRole('button', { name: 'Start the trial' })).toBeEnabled()
  })

  it('takes over a symbol that was typed and not added', async () => {
    const { calls } = open(() => ({ body: PLAN }))
    await userEvent.click(await screen.findByRole('radio', { name: 'Generated market' }))
    await userEvent.type(screen.getByLabelText('Generated symbols'), 'syn-byte')
    await screen.findByText('model-x (Shared)')
    await userEvent.click(screen.getByRole('button', { name: 'Start the trial' }))
    await waitFor(() => expect(calls.find((call) => call.path === '/agents/5/trials')?.body).toMatchObject({ market: 'generated', symbols: ['SYN-ALFA', 'SYN-BYTE'] }))
  })

  it('shows why the server would refuse it', async () => {
    open(() => apiError(422, 'too_many_runs', 'This trial takes 600 runs of the agent and at most 300 are allowed.'))
    expect(await screen.findByText('This trial cannot start')).toBeInTheDocument()
    expect(screen.getByText(/at most 300 are allowed/)).toBeInTheDocument()
  })

  it('can be asked again for an estimate that did not come, because there is no start without one', async () => {
    let away = true
    open(() => (away ? apiError(503, 'unavailable', 'The server is restarting.') : { body: PLAN }))
    expect(await screen.findByText('The server is restarting.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start the trial' })).toHaveAttribute('aria-disabled', 'true')
    away = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('model-x (Shared)')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start the trial' })).not.toHaveAttribute('aria-disabled')
  })
})

describe('the page of a trial', () => {
  const detail: RepetitionDetail = {
    ...REPETITION(1, 0.99, 'Drawdown stop.'),
    orders: [{ submitted_ts: '2024-06-03T13:30:00Z', symbol: 'AAPL', side: 'buy', type: 'market', qty: '5', notional: null, limit_price: null, stop_price: null, status: 'filled', filled_qty: '5', avg_fill_price: '190.00', reject_reason: '', source: 'agent', note: '' }],
    runs: [{ number: 1, world_ts: '2024-05-31T20:00:00Z', status: 'done', summary: 'Bought the leader.', market_view: '', actions: [], confidence: null, orders: 1, error: '', model: 'model-x', tokens: 1000 }],
  }
  const open = (trial: TrialDetail, comparable: Trial[] = [], search = '') => {
    mockApi((call) => {
      if (call.path === `/agent-trials/${trial.id}`) return { body: trial }
      if (call.path === `/agent-trials/${trial.id}/repetitions/1`) return { body: detail }
      if (call.path === '/agent-trials/8') return { body: comparable[0] }
      if (call.path === '/agent-trials') return { body: { items: comparable, next_cursor: null } }
      if (call.path === '/agents') return { body: { items: [AGENT], next_cursor: null } }
      return { body: { items: [], next_cursor: null } }
    })
    renderRoutes([{ path: '/ai/agents/trials/:trialId', element: <TrialPage /> }], { path: `/ai/agents/trials/${trial.id}${search}` })
  }

  it('gives median and range, the counts against the alternatives, and the reports of a repetition', async () => {
    open(makeTrial())
    const tiles = await screen.findByRole('region', { name: 'Median and range of the repetitions' })
    expect(tiles).toHaveTextContent('+2.0%')
    expect(tiles).toHaveTextContent('Range: −1.0% to +5.0%')
    const against = screen.getByRole('table', { name: 'The agent against the alternatives' })
    expect(within(against).getByRole('row', { name: /Holding SPY/ })).toHaveTextContent('in 1 of 3')
    expect(within(against).getByRole('row', { name: /equal parts/ })).toHaveTextContent('No prices for AAPL.')
    expect(screen.getByText(/they do not show how the agent would do in another one/)).toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('row', { name: 'Open repetition 1' }))
    const drawer = await screen.findByRole('dialog', { name: 'Repetition 1' })
    expect(await within(drawer).findByText('Bought the leader.')).toBeInTheDocument()
    expect(drawer).toHaveTextContent('Buy 5 AAPL')
  })

  it('says above the figures how many runs did not succeed, and in the list', async () => {
    open(makeTrial({ failed_runs: 3 }))
    const notice = await screen.findByText(/^3 of 18 runs did not succeed\. The agent decided nothing there/)
    const tiles = screen.getByRole('region', { name: 'Median and range of the repetitions' })
    expect(notice.compareDocumentPosition(tiles) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0)
    cleanup()
    open(makeTrial())
    await screen.findByRole('region', { name: 'Median and range of the repetitions' })
    expect(screen.queryByText(/did not succeed/)).not.toBeInTheDocument()
    cleanup()
    mockApi(() => ({ body: { items: [makeTrial({ failed_runs: 1 }), makeTrial({ id: 8 })], next_cursor: null } }))
    renderRoutes([{ path: '/', element: <TrialsPage /> }])
    expect(await screen.findAllByText(/failed run/)).toHaveLength(1)
    expect(screen.getByRole('row', { name: /trial 7/ })).toHaveTextContent('1 failed run')
  })

  it('does not ask for a trial again that was just deleted', async () => {
    let deleted = false
    const calls = mockApi((call) => {
      if (call.method === 'DELETE') {
        deleted = true
        return { body: {} }
      }
      if (call.path === '/agent-trials/7' && !deleted) return { body: makeTrial() }
      if (call.path === '/agent-trials/7' || call.query.get('comparable_to_id') === '7') return deleted ? apiError(404, 'agent_trial_not_found', 'Trial not found.') : { body: { items: [], next_cursor: null } }
      return { body: { items: [], next_cursor: null } }
    })
    renderRoutes([{ path: '/ai/agents/trials/:trialId', element: <TrialPage /> }, { path: '/ai/agents/trials', element: <TrialsPage /> }], { path: '/ai/agents/trials/7' })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Delete' }))
    await user.click(await screen.findByRole('button', { name: 'Delete trial' }))
    expect(await screen.findByText('No trials yet')).toBeInTheDocument()
    const afterwards = calls.slice(calls.findIndex((call) => call.method === 'DELETE') + 1)
    expect(afterwards.filter((call) => call.path === '/agent-trials/7' || call.query.get('comparable_to_id') === '7')).toEqual([])
  })

  it.each([
    { reply: () => Promise.reject(new TypeError('Failed to fetch')), after: 'canceled', notice: /The action may have been carried out all the same/, times: 1 },
    { reply: () => apiError(409, 'trial_finished', 'The trial has ended already.'), after: 'running', notice: /The trial has ended already\./, times: 2 },
  ] as const)('says once that a cancellation got no answer: the page shows what became of it ($after)', async ({ reply, after, notice, times }) => {
    let status: Trial['status'] = 'running'
    mockApi((call) => {
      if (call.path === '/agent-trials/7/cancel') {
        status = after
        return reply()
      }
      return { body: call.path === '/agent-trials/7' ? makeTrial({ status }) : { items: [], next_cursor: null } }
    })
    renderRoutes([{ path: '/ai/agents/trials/:trialId', element: <TrialPage /> }], { path: '/ai/agents/trials/7' })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Cancel trial' }))
    await user.click(await screen.findByRole('button', { name: 'Cancel the trial' }))
    await screen.findAllByText(notice)
    await waitFor(() => expect(document.querySelector('body > span[role="status"]')).toHaveTextContent(notice)) // what is read out does not count
    expect(screen.getAllByText(notice)).toHaveLength(times)
    expect(screen.queryAllByText('Canceled')).toHaveLength(after === 'canceled' ? 1 : 0)
  })

  it('says that the spread of the demo model is zero because it always answers the same', async () => {
    open(makeTrial({ provider: { id: 1, name: 'Demo', protocol: 'mock', demo: true }, training: { state: 'untrained', until: null } }))
    expect(await screen.findByText('The spread is zero because this is the demo model')).toBeInTheDocument()
    expect(screen.getByText(/2 sessions from Jun 3, 2024 to Jun 4, 2024/)).toBeInTheDocument()
  })

  it('gives no median for one repetition, and says why the trial stopped', async () => {
    const none = { total_return: null, max_drawdown: null, trades: null, costs: null }
    open(makeTrial({ status: 'stopped', error: 'The provider of this trial was removed.', finished_repetitions: 1, results: [REPETITION(1, 1.01)], median_curve: null, spreads: none }))
    expect(await screen.findByText('The trial stopped early')).toBeInTheDocument()
    expect(screen.getByText(/1 finished repetition is kept/)).toBeInTheDocument()
    expect(screen.getByText(/need at least two finished repetitions/)).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Median and range of the repetitions' })).not.toBeInTheDocument()
  })

  it('lays another trial over the same market over this one', async () => {
    const other = makeTrial({ id: 8, agent_name: 'Careful', model: 'model-y' })
    open(makeTrial(), [other], '?with=8')
    const table = await screen.findByRole('table', { name: 'The two trials side by side' })
    expect(within(table).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['Median and range', 'Trial 7', 'Trial 8'])
    expect(within(table).getByRole('row', { name: /^Model/ })).toHaveTextContent('model-x (Mine)model-y (Mine)')
    expect(screen.getByText('Both trials have the same median and the same range.')).toBeInTheDocument()
  })
})
