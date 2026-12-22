import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { AgentForm } from './AgentForm'
import { AgentsPage } from './AgentsPage'
import type { Agent } from './api'
import { addSymbols, defaultAgentForm, describeSchedule, formFromAgent, fractionToPercent, toAgentConfig, toAgentInput, validateAgentForm, type AgentFormState } from './form'

afterEach(() => vi.unstubAllGlobals())

const valid: AgentFormState = { ...defaultAgentForm(3), name: 'Momentum', symbols: ['AAPL', 'MSFT'] }

describe('agent form rules', () => {
  it('requires a name, an account and a universe', () => {
    expect(validateAgentForm(defaultAgentForm())).toEqual({
      name: 'Give the agent a name.',
      accountId: 'Choose the paper account the agent trades.',
      symbols: 'Add at least one symbol, or let the agent trade any symbol of its world.',
    })
    expect(validateAgentForm(valid)).toEqual({})
    // "Any symbol" needs no list.
    expect(validateAgentForm({ ...valid, universeMode: 'any', symbols: [] })).toEqual({})
    expect(validateAgentForm({ ...valid, symbols: Array.from({ length: 31 }, (_, index) => `S${index}`) }).symbols).toMatch(/at most 30/)
  })

  it('checks each schedule kind', () => {
    expect(validateAgentForm({ ...valid, scheduleKind: 'interval', minutes: '3' }).minutes).toMatch(/at least 5/)
    expect(validateAgentForm({ ...valid, scheduleKind: 'interval', minutes: '15' })).toEqual({})
    expect(validateAgentForm({ ...valid, scheduleKind: 'market_open', minutes: '400' }).minutes).toMatch(/between 0 and 389/)
    expect(validateAgentForm({ ...valid, scheduleKind: 'daily', time: '25:00' }).time).toMatch(/HH:MM/)
    expect(validateAgentForm({ ...valid, scheduleKind: 'daily', time: '14:30' })).toEqual({})
    expect(validateAgentForm({ ...valid, everyBars: '0' }).everyBars).toBeDefined()
  })

  it('bounds the risk limits and budgets', () => {
    const errors = validateAgentForm({ ...valid, maxOrderPct: '0', maxPositionPct: '120', maxGrossLeverage: '5', maxOrdersPerRun: '0', maxOrdersPerDay: '501', dailyLossLimitPct: 'abc', maxDrawdownPct: '', maxSteps: '31', maxTokensPerRun: '10', maxSeconds: '5', allowedOrderTypes: [] })
    expect(Object.keys(errors).sort()).toEqual(['allowedOrderTypes', 'dailyLossLimitPct', 'maxDrawdownPct', 'maxGrossLeverage', 'maxOrderPct', 'maxOrdersPerDay', 'maxOrdersPerRun', 'maxPositionPct', 'maxSeconds', 'maxSteps', 'maxTokensPerRun'])
    expect(validateAgentForm({ ...valid, maxOrderPct: '30', maxPositionPct: '25' }).maxOrderPct).toMatch(/cannot be larger/)
    expect(validateAgentForm({ ...valid, maxOrdersPerRun: '30', maxOrdersPerDay: '20' }).maxOrdersPerRun).toMatch(/cannot exceed/)
  })

  it('sends percentages as fractions and keeps the server defaults', () => {
    const config = toAgentConfig(valid)
    expect(config.risk).toMatchObject({ max_order_pct: 0.1, max_position_pct: 0.25, max_gross_leverage: 1, max_orders_per_run: 5, max_orders_per_day: 20, daily_loss_limit_pct: 0.05, max_drawdown_pct: 0.25, allow_short: false })
    expect(config.autonomy).toBe('propose')
    expect(config.schedule).toEqual({ kind: 'after_close', minutes: 0, time: null, session_only: true, every_bars: 1 })
    expect(toAgentConfig({ ...valid, maxOrderPct: '12.5' }).risk?.max_order_pct).toBe(0.125)
    expect(fractionToPercent(0.07, '5')).toBe('7')
    expect(toAgentInput({ ...valid, name: '  Momentum ' })).toMatchObject({ name: 'Momentum', account_id: 3, provider_id: null })
  })

  it('round-trips an agent and describes its schedule', () => {
    const agent = { id: 1, account_id: 3, name: 'Momentum', instructions: 'Buy strength', provider_id: 2, model: 'm', status: 'paused', config: toAgentConfig({ ...valid, scheduleKind: 'interval', minutes: '30', autonomy: 'execute', maxDrawdownPct: '15' }) } as unknown as Agent
    const state = formFromAgent(agent)
    expect(state).toMatchObject({ name: 'Momentum', accountId: 3, scheduleKind: 'interval', minutes: '30', autonomy: 'execute', maxDrawdownPct: '15', providerId: 2, symbols: ['AAPL', 'MSFT'] })
    expect(describeSchedule(agent.config, false)).toBe('Every 30 minutes during the regular session')
    expect(describeSchedule(agent.config, true)).toBe('After every bar of the replay')
  })

  it('adds typed symbols once, upper-cased', () => {
    expect(addSymbols(['AAPL'], 'msft, aapl  spy;')).toEqual(['AAPL', 'MSFT', 'SPY'])
  })
})

describe('AgentForm', () => {
  function setup(initial: AgentFormState, onSubmit = vi.fn()) {
    mockApi((call) => {
      if (call.path === '/accounts') return { body: { items: [{ id: 3, name: 'Paper one', world_id: 1, world_kind: 'live' }], next_cursor: null } }
      if (call.path === '/worlds') return { body: { items: [{ id: 1, name: 'Live market', kind: 'live' }], next_cursor: null } }
      if (call.path === '/llm/providers') return { body: [] }
      return undefined
    })
    renderRoutes([{ path: '/', element: <AgentForm initial={initial} submitLabel="Create agent" onSubmit={onSubmit} onCancel={vi.fn()} /> }])
    return onSubmit
  }

  it('shows the errors and does not submit an invalid agent', async () => {
    const user = userEvent.setup()
    const onSubmit = setup(defaultAgentForm())
    await user.click(screen.getByRole('button', { name: 'Create agent' }))
    expect(await screen.findByText('Give the agent a name.')).toBeInTheDocument()
    expect(screen.getByText('Choose the paper account the agent trades.')).toBeInTheDocument()
    expect(screen.getByText(/Add at least one symbol/)).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('explains the default of every risk limit', () => {
    setup(valid)
    expect(screen.getByLabelText(/Largest single order/)).toHaveValue('10')
    expect(screen.getByText(/Caps the notional of one order.*Default: 10 % of equity\./)).toBeInTheDocument()
    expect(screen.getByText(/the agent is paused\. Default: 25 % from the peak\./)).toBeInTheDocument()
  })

  it('asks for an explicit confirmation before autonomy "execute"', async () => {
    const user = userEvent.setup()
    const onSubmit = setup(valid)
    await screen.findByRole('option', { name: /Paper one/ })
    const autonomy = screen.getByRole('radiogroup', { name: 'Autonomy' })
    expect(within(autonomy).getByRole('radio', { name: /Propose/ })).toBeChecked()

    await user.click(within(autonomy).getByRole('radio', { name: /Execute/ }))
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText('Let this agent place orders by itself?')).toBeInTheDocument()
    // Declining keeps "propose".
    await user.click(within(dialog).getByRole('button', { name: 'Keep “propose”' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(within(autonomy).getByRole('radio', { name: /Propose/ })).toBeChecked()

    await user.click(within(autonomy).getByRole('radio', { name: /Execute/ }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Yes, allow it to execute' }))
    await waitFor(() => expect(within(autonomy).getByRole('radio', { name: /Execute/ })).toBeChecked())
    expect(screen.getByText('This agent places orders without asking')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Create agent' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalled())
    expect(onSubmit.mock.calls[0]?.[0]).toMatchObject({ name: 'Momentum', account_id: 3, config: { autonomy: 'execute', universe: { mode: 'list', symbols: ['AAPL', 'MSFT'] } } })
  })
})

describe('AgentsPage', () => {
  it('asks before it starts an agent that trades without approval', async () => {
    const agent = { id: 5, account_id: 3, name: 'Momentum', instructions: '', provider_id: null, model: '', status: 'paused', error: '', consecutive_failures: 0, next_run_at: null, last_run_at: null, config: toAgentConfig({ ...valid, autonomy: 'execute' }) } as unknown as Agent
    const calls = mockApi((call) => {
      if (call.path === '/agents') return { body: { items: [agent], next_cursor: null } }
      if (call.path === '/agents/5/start') return { body: { ...agent, status: 'active' } }
      if (call.path === '/accounts') return { body: [] }
      return undefined
    })
    renderRoutes([{ path: '/', element: <AgentsPage /> }])
    const user = userEvent.setup()
    const row = (await screen.findByRole('link', { name: 'Momentum' })).closest('tr') as HTMLElement
    await user.click(within(row).getByRole('button', { name: /actions/i }))
    await user.click(await screen.findByRole('menuitem', { name: 'Start' }))
    const dialog = await screen.findByRole('alertdialog').catch(() => screen.findByRole('dialog'))
    expect(dialog).toHaveTextContent('without asking you')
    expect(calls.some((call) => call.path === '/agents/5/start')).toBe(false)
    await user.click(within(dialog).getByRole('button', { name: 'Start agent' }))
    await waitFor(() => expect(calls.some((call) => call.path === '/agents/5/start')).toBe(true))
  })
})
