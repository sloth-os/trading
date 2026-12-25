import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { NewOptimizationPage } from '../optimizations/NewOptimizationPage'
import { mockApi, type MockReply } from '../trade/testing'
import { NewBacktestPage } from './NewBacktestPage'

afterEach(() => vi.unstubAllGlobals())

const LONG = { name: 'Trend', mode: 'signals', universe: ['SYN-ALFA'], params: { fast: { value: 10, type: 'int', min: 5, max: 20, step: 5 } }, signals: { long_entry: 'close > sma(close, fast)' } }
const SHORT = { ...LONG, signals: { short_entry: 'close < sma(close, fast)' } }

const FORMS = [
  { form: 'backtest', page: <NewBacktestPage />, run: 'Run backtest', path: '/backtests' },
  { form: 'optimization', page: <NewOptimizationPage />, run: 'Run optimization', path: '/optimizations' },
]

/** Opens a run form with its strategy chosen. `sent` gives the configuration of the test that was started. */
async function openForm(
  { page, path }: (typeof FORMS)[number],
  spec: object = LONG,
  { start = () => ({ status: 202, body: { id: 9 } }), search = () => ({ body: [] }) }: Partial<Record<'start' | 'search', () => MockReply | Promise<MockReply>>> = {},
) {
  const strategy = { id: 3, name: 'Trend', description: '', archived: false, version: 1, current_version: 1, tags: [], spec, created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z' }
  const calls = mockApi((call) => {
    if (call.path === '/quant/reference') return { body: { limits: {}, language: {} } }
    if (call.path === '/meta') return { body: { data_mode: 'market' } }
    if (call.path === '/strategies') return { body: { items: [strategy], next_cursor: null } }
    if (call.path === '/strategies/3') return { body: strategy }
    if (call.path === '/market/search') return search()
    if (call.method === 'POST' && call.path === path) return start()
    return { body: { items: [], next_cursor: null } }
  })
  renderRoutes([{ path: '/', element: page }, { path: '*', element: <p>The run has started</p> }], { path: '/?strategy=3' })
  expect(await within(await screen.findByRole('list', { name: 'Symbols to test' })).findByText('SYN-ALFA')).toBeVisible()
  const started = () => calls.filter((call) => call.method === 'POST' && call.path === path).map((call) => (call.body as { config: Record<string, unknown> }).config)
  const sent = () => started().map((config) => (config.backtest ?? config) as Record<string, unknown>)
  return { user: userEvent.setup(), sent }
}

describe.each(FORMS)('the form of a new $form', (form) => {
  const run = () => screen.getByRole('button', { name: form.run })

  it('does not start without a symbol that was typed, but not added', async () => {
    const { user, sent } = await openForm(form)
    const field = screen.getByRole('combobox', { name: 'Add a symbol' })
    await user.type(field, 'syn-watt')
    await user.click(run())
    expect(screen.getByText('“syn-watt” is not part of the test yet. Add it, or empty the field.')).toBeVisible()
    expect(sent()).toEqual([])
    await user.click(screen.getByRole('button', { name: 'Add' }))
    expect(field).toHaveValue('')
    await user.click(run())
    await screen.findByText('The run has started')
    expect(sent()).toMatchObject([{ symbols: ['SYN-ALFA', 'SYN-WATT'] }])
  })

  it('takes one symbol after the other, before their names have been looked up', async () => {
    const search = () => new Promise<MockReply>((resolve) => setTimeout(() => resolve({ body: [] }), 300))
    const { user, sent } = await openForm(form, LONG, { search })
    await user.type(screen.getByRole('combobox', { name: 'Add a symbol' }), 'syn-watt{Enter}syn-bank{Enter}')
    const listed = within(screen.getByRole('list', { name: 'Symbols to test' }))
    expect(await listed.findByText('SYN-BANK')).toBeVisible()
    await user.click(run())
    await screen.findByText('The run has started')
    expect(sent()).toMatchObject([{ symbols: ['SYN-ALFA', 'SYN-WATT', 'SYN-BANK'] }])
  })

  it('names what cannot be a symbol, and reads BRK/B and BTC/USD as the server does', async () => {
    const { user, sent } = await openForm(form)
    const field = screen.getByRole('combobox', { name: 'Add a symbol' })
    for (const text of ['S&P 500', 'brk/b', 'btc/usd']) {
      await user.type(field, text)
      await user.click(screen.getByRole('button', { name: 'Add' }))
    }
    expect(screen.getByText(/^“S&P 500” is not a symbol\. Remove it/)).toBeVisible()
    const benchmark = screen.getByRole('textbox', { name: 'Benchmark' })
    await user.clear(benchmark)
    await user.type(benchmark, 'S&P 500')
    await user.click(run())
    expect(benchmark).toHaveAccessibleDescription(/^Enter one symbol, such as SPY, or leave the field empty\./)
    expect(sent()).toEqual([])

    await user.click(screen.getByRole('button', { name: 'Remove S&P 500' }))
    expect(screen.queryByText(/is not a symbol/)).not.toBeInTheDocument()
    await user.clear(benchmark)
    await user.type(benchmark, 'brk/b')
    await user.click(run())
    await screen.findByText('The run has started')
    expect(sent()).toMatchObject([{ symbols: ['SYN-ALFA', 'BRK.B', 'BTC-USD'], benchmark: 'BRK.B' }])
  })

  it('leads to the list when nobody knows whether the run was started', async () => {
    const { user, sent } = await openForm(form, LONG, { start: () => Promise.reject(new TypeError('Failed to fetch')) })
    await user.click(run())
    expect(await screen.findByText(`The ${form.form} may have been started. Look at the list of ${form.form}s before you start it again.`)).toBeVisible()
    expect(screen.getByText('No answer from the server')).toBeVisible()
    expect(sent()).toHaveLength(1)
  })

  it('says that the short entries of a strategy would be refused, and allows them with one click', async () => {
    const { user, sent } = await openForm(form, SHORT)
    const notice = () => screen.queryByText('This strategy sells short, which the test does not allow')
    expect(notice()).toBeVisible()
    await user.click(screen.getByRole('radio', { name: 'Margin' }))
    expect(screen.getByText(/^Leverage is possible; short selling only when it is allowed/)).toBeVisible()
    expect(notice()).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Allow short selling' }))
    expect(notice()).not.toBeInTheDocument()
    expect(screen.getByText('Leverage and short selling are possible.')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: /^Allow short selling/ })).toBeChecked()
    await user.click(run())
    await screen.findByText('The run has started')
    await waitFor(() => expect(sent()).toMatchObject([{ account_kind: 'margin', settings: { allow_short: true } }]))
  })

  it('checks the costs before the start and offers only those that act in a test', async () => {
    const { user, sent } = await openForm(form)
    await user.click(screen.getByRole('switch', { name: /^Customize costs and rules/ }))
    expect(screen.queryByLabelText('Spread')).not.toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Commission'), 'Flat per order')
    expect(screen.queryByLabelText('Minimum per order')).not.toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Commission'), 'Percent of order value')
    expect(screen.getByLabelText('Minimum per order')).toBeVisible()
    const rate = screen.getByLabelText('Rate')
    const slippage = screen.getByLabelText('Slippage')
    await user.clear(rate)
    await user.type(rate, '10')
    await user.clear(slippage)
    await user.click(run())
    expect(rate).toHaveAccessibleDescription(/^Enter a number between 0 and 5\./)
    expect(slippage).toHaveAccessibleDescription(/^Enter a number between 0 and 500\./)
    expect(sent()).toEqual([])

    await user.clear(rate)
    await user.type(rate, '0.1')
    await user.type(slippage, '3')
    await user.selectOptions(screen.getByLabelText('A take profit fills when the price'), 'Trades through the limit')
    await user.click(run())
    await screen.findByText('The run has started')
    expect(sent()).toMatchObject([{ settings: { commission: { kind: 'percent', rate: '0.001', minimum: '0' }, slippage_bps: '3', limit_fill: 'through' } }])
  })

  it('says nothing about short selling for a strategy that only buys', async () => {
    await openForm(form)
    expect(screen.queryByText(/sells short/)).not.toBeInTheDocument()
  })
})
