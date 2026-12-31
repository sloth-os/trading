import { cleanup, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Link } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, networkError } from '@/lib/api/errors'
import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { AgentForm } from './AgentForm'
import { AgentsPage } from './AgentsPage'
import type { Agent, AgentInput } from './api'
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
    // No symbol is left out without a word.
    const many = Array.from({ length: 31 }, (_, index) => `SYM${index}`)
    for (const universeMode of ['list', 'any'] as const) {
      expect(validateAgentForm({ ...valid, universeMode, symbols: many })).toEqual({ symbols: 'The list can have at most 30 symbols, not 31.' })
      expect(toAgentConfig({ ...valid, universeMode, symbols: many.slice(1) }).universe).toEqual({ mode: universeMode, symbols: many.slice(1) })
    }
    expect(validateAgentForm({ ...valid, symbols: Array.from({ length: 31 }, (_, index) => `S${index}`) }).symbols).toMatch(/at most 30/)
  })

  it('checks each schedule kind', () => {
    expect(validateAgentForm({ ...valid, scheduleKind: 'interval', minutes: '3' }).minutes).toMatch(/at least 5/)
    expect(validateAgentForm({ ...valid, scheduleKind: 'interval', minutes: '15' })).toEqual({})
    expect(validateAgentForm({ ...valid, scheduleKind: 'market_open', minutes: '400' }).minutes).toMatch(/between 0 and 389/)
    expect(validateAgentForm({ ...valid, scheduleKind: 'daily', time: '25:00' }).time).toMatch(/HH:MM/)
    expect(validateAgentForm({ ...valid, scheduleKind: 'daily', time: '14:30' })).toEqual({})
    expect(validateAgentForm({ ...valid, everyBars: '0' }, true).everyBars).toBeDefined()
  })

  it('checks and sends only the schedule that is shown for the account', () => {
    const interval = { ...valid, scheduleKind: 'interval' as const, minutes: '0', everyBars: '3' }
    expect(validateAgentForm(interval, true)).toEqual({})
    // The server checks the whole schedule: what is not shown must be right as well.
    expect(toAgentConfig(interval, true).schedule).toEqual({ kind: 'after_close', minutes: 0, time: null, session_only: true, every_bars: 3 })
    expect(toAgentConfig({ ...interval, scheduleKind: 'daily', time: '9' }, true).schedule).toMatchObject({ kind: 'after_close', time: null })
    expect(toAgentConfig({ ...interval, minutes: '30' }, true).schedule).toMatchObject({ kind: 'interval', minutes: 30, every_bars: 3 })
    expect(validateAgentForm({ ...valid, everyBars: 'x' })).toEqual({})
    expect(toAgentConfig({ ...valid, everyBars: 'x' }).schedule).toMatchObject({ every_bars: 1 })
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
  function setup(initial: AgentFormState, onSubmit = vi.fn(async (_input: AgentInput) => '/agents/5'), kind: 'live' | 'replay' = 'live') {
    mockApi((call) => {
      if (call.path === '/accounts') return { body: { items: [{ id: 3, name: 'Paper one', world_id: 1, world_kind: kind }], next_cursor: null } }
      if (call.path === '/worlds') return { body: { items: [{ id: 1, name: 'A market', kind }], next_cursor: null } }
      if (call.path === '/llm/providers') return { body: [] }
      if (call.path === '/market/search') return { body: call.query.get('q')?.toLowerCase() === 'alfa' ? [{ symbol: 'SYN-ALFA', name: 'Alfa Robotics', exchange: 'SYN', asset_class: 'synthetic', currency: 'USD' }] : [] }
      return undefined
    })
    const form = (
      <>
        <Link to="/agents">All agents</Link>
        <AgentForm initial={initial} submitLabel="Create agent" onSubmit={onSubmit} onCancel={vi.fn()} />
      </>
    )
    renderRoutes([{ path: '/', element: form }, { path: '/agents', element: <p>List of agents</p> }, { path: '/agents/:id', element: <p>Saved agent</p> }])
    return onSubmit
  }

  it('asks before what was typed is left behind, and not when there is nothing or it was saved', async () => {
    const user = userEvent.setup()
    setup({ ...defaultAgentForm(3), name: 'Momentum', instructions: 'Buy', symbols: ['SYN-ALFA'] })
    const instructions = await screen.findByLabelText(/^Instructions/)
    await user.type(instructions, ' strength')
    await user.click(screen.getByRole('link', { name: 'All agents' }))
    const question = await screen.findByRole('alertdialog', { name: 'Discard the unsaved changes?' })
    await user.click(within(question).getByRole('button', { name: 'Keep editing' }))
    expect(instructions).toHaveValue('Buy strength')
    await user.click(screen.getByRole('button', { name: 'Create agent' }))
    expect(await screen.findByText('Saved agent')).toBeInTheDocument()
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()

    cleanup()
    setup(defaultAgentForm(3))
    await user.click(await screen.findByRole('link', { name: 'All agents' }))
    expect(await screen.findByText('List of agents')).toBeInTheDocument()
  })

  it('shows the errors and does not submit an invalid agent', async () => {
    const user = userEvent.setup()
    const onSubmit = setup(defaultAgentForm())
    await user.click(screen.getByRole('button', { name: 'Create agent' }))
    expect(await screen.findByText('Give the agent a name.')).toBeInTheDocument()
    expect(screen.getByText('Choose the paper account the agent trades.')).toBeInTheDocument()
    expect(screen.getByText(/Add at least one symbol/)).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
    // The button is far below: the first field that is wrong comes into view, and the message stands where the click was.
    expect(screen.getByLabelText(/^Name/)).toHaveFocus()
    expect(screen.getByText('Some fields need your attention before the agent can be saved.').compareDocumentPosition(screen.getByRole('button', { name: 'Create agent' }))).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    await user.type(screen.getByLabelText(/^Name/), 'Momentum')
    await user.selectOptions(screen.getByLabelText(/^Paper account/), '3')
    await user.click(screen.getByRole('button', { name: 'Create agent' }))
    expect(screen.getByLabelText('Symbols')).toHaveFocus()
  })

  it('leads to the order types when none is allowed', async () => {
    setup({ ...valid, allowedOrderTypes: [] })
    await userEvent.click(screen.getByRole('button', { name: 'Create agent' }))
    expect(screen.getByRole('group', { name: 'Allowed order types' })).toHaveFocus()
  })

  it('takes over a symbol that was typed and not added', async () => {
    const onSubmit = setup(valid, vi.fn((_input: AgentInput) => new Promise<string>(() => undefined)))
    await userEvent.type(screen.getByLabelText('Symbols'), 'spy')
    await userEvent.click(screen.getByRole('button', { name: 'Create agent' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalled())
    expect(onSubmit.mock.calls[0]?.[0].config.universe?.symbols).toEqual(['AAPL', 'MSFT', 'SPY'])
    expect(within(screen.getByRole('list', { name: 'Universe symbols' })).getByText('SPY')).toBeInTheDocument()
    expect(screen.getByLabelText('Symbols')).toHaveValue('')
  })

  it('takes the marked match with Enter, and what was typed when nothing matches', async () => {
    setup({ ...valid, symbols: [] })
    const symbols = () => within(screen.getByRole('list', { name: 'Universe symbols' })).getAllByRole('listitem').map((item) => item.textContent)
    // At once: the field waits for the matches.
    await userEvent.type(screen.getByLabelText('Symbols'), 'alfa{Enter}')
    await waitFor(() => expect(symbols()).toEqual(['SYN-ALFA']))
    await userEvent.type(screen.getByLabelText('Symbols'), 'brk-b')
    await screen.findByText(/No symbols match “brk-b”/)
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(symbols()).toEqual(['SYN-ALFA', 'BRK-B']))
  })

  it('leads to the symbols when the server does not know one', async () => {
    setup(valid, vi.fn().mockRejectedValue(new ApiError({ status: 422, code: 'unknown_symbol', message: 'This account’s world has no data for: APPLE', details: { symbols: ['APPLE'] } })))
    await userEvent.type(screen.getByLabelText('Symbols'), 'apple')
    await userEvent.click(screen.getByRole('button', { name: 'Create agent' }))
    await waitFor(() => expect(screen.getByLabelText('Symbols')).toHaveFocus())
    expect(screen.getByLabelText('Symbols')).toHaveAccessibleDescription(/no data for: APPLE/)
  })

  it('keeps the keyboard in the list of symbols when one is removed', async () => {
    setup(valid)
    screen.getByRole('button', { name: 'Remove AAPL' }).focus()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remove MSFT' })).toHaveFocus())
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByLabelText('Symbols')).toHaveFocus())
  })

  it('explains the default of every risk limit', () => {
    setup(valid)
    expect(screen.getByLabelText(/Largest single order/)).toHaveValue('10')
    expect(screen.getByText(/Caps the notional of one order.*Default: 10% of equity\./)).toBeInTheDocument()
    expect(screen.getByText(/the agent is paused\. Default: 25% from the peak\./)).toBeInTheDocument()
  })

  it('leads to the list when nobody knows whether the agent was created', async () => {
    setup(valid, vi.fn().mockRejectedValue(networkError(undefined, true)))
    await screen.findByRole('option', { name: /Paper one/ })
    await userEvent.click(screen.getByRole('button', { name: 'Create agent' }))
    expect(await screen.findByText('No answer from the server. The agent may have been created. Look at the list of agents before you create it again.')).toBeVisible()
  })

  it('says of a replay world that a proposal expires with the next step', async () => {
    setup(valid)
    expect(await screen.findByRole('radio', { name: 'Propose (recommended)' })).toBeChecked()
    expect(screen.queryByText(/expires as soon as the clock/)).not.toBeInTheDocument()

    cleanup()
    setup(valid, undefined, 'replay')
    expect(await screen.findByText(/expires as soon as the clock of the replay world moves/)).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Propose' })).toBeChecked()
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
