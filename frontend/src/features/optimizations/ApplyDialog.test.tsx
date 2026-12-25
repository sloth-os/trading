import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiError, mockApi, type MockReply } from '@/features/trade/testing'
import { renderRoutes } from '@/test/render'

import { OptimizationPage } from './OptimizationPage'

afterEach(() => vi.unstubAllGlobals())

const searched = {
  name: 'Trend',
  universe: ['SPY'],
  params: { fast: { value: 5, type: 'int', min: 5, max: 15 }, slow: { value: 30, type: 'int' } },
  indicators: { fast_ma: 'sma(close, fast)' },
  signals: { long_entry: 'crossover(fast_ma, slow_ma)' },
  risk: { stop_loss_pct: 0.1, take_profit_pct: 0.3 },
}
const best = { fast: 10, slow: 40 }
const trial = { params: best, objective: 1.2, eligible: true, in_sample: null }
const optimization = {
  id: 7,
  name: 'Search',
  strategy_id: 4,
  strategy_version: 1,
  spec: searched,
  config: { backtest: { start: '2021-01-04', end: '2022-12-30' } },
  status: 'done',
  progress: 1,
  summary: { objective: 'sharpe', method: 'grid', grid_size: 1, best_params: best, top: [], warnings: [] },
  trials: [trial],
  walk_forward: null,
  tries: null,
  error: '',
  job_id: 1,
}

/** The page of a finished search of version 1, with a strategy that is at version 2 and has these rules now, or is gone. */
async function openDialog(present: object | null, answer = (): MockReply | Promise<MockReply> => ({ status: 201, body: { id: 4, name: 'Trend', version: 3, spec: present } })) {
  const calls = mockApi((call) => {
    if (call.path === '/optimizations/7') return { body: optimization }
    if (call.path === '/strategies/4') return present ? { body: { id: 4, name: 'Trend', version: 2, spec: present } } : apiError(404, 'strategy_not_found', 'This strategy does not exist.')
    if (call.path === '/optimizations/7/apply') return answer()
    return undefined
  })
  renderRoutes([{ path: '/optimizations/:optimizationId', element: <OptimizationPage /> }], { path: '/optimizations/7' })
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Apply the best parameters' }))
  const dialog = await screen.findByRole('dialog', { name: 'Apply this parameter set?' })
  const create = await within(dialog).findByRole('button', { name: present ? 'Create new version' : 'Create strategy' })
  await waitFor(() => expect(create).toBeEnabled())
  const sent = () => calls.find((call) => call.path === '/optimizations/7/apply')?.body
  return { user, dialog, create, sent }
}

describe('applying the parameters of a search', () => {
  it('names the version that was searched and leads to it', async () => {
    await openDialog(searched)
    expect(screen.getByRole('link', { name: 'Strategy version 1', hidden: true })).toHaveAttribute('href', '/strategies/4?version=1')
  })

  it('keeps the present rules of a strategy that has changed since', async () => {
    const { user, dialog, create, sent } = await openDialog({ ...searched, risk: { stop_loss_pct: 0.05 } })
    expect(dialog).toHaveTextContent('The search ran on version 1. The strategy has changed since: it is at version 2.')
    expect(within(dialog).getByRole('radio', { name: 'The present rules, version 2' })).toBeChecked()
    expect(within(dialog).queryByRole('list', { name: 'Changes that are undone' })).not.toBeInTheDocument()
    await user.click(create)
    await waitFor(() => expect(sent()).toMatchObject({ params: best, base: 'current' }))
    expect(await screen.findByText('Saved as version 3 of Trend')).toBeInTheDocument()
  })

  it.each([
    { strategy: searched, words: 'The parameters may have been saved. Look at the versions of the strategy before you save them again.' },
    { strategy: null, words: 'The strategy may have been created. Look at the list of your strategies before you create it again.' },
  ])('leads to the right place when nobody knows whether the parameters were saved: $words', async ({ strategy, words }) => {
    const { user, dialog, create } = await openDialog(strategy, () => Promise.reject(new TypeError('Failed to fetch')))
    await user.click(create)
    expect(await within(dialog).findByText(words)).toBeVisible()
  })

  it('says what the searched rules undo before they are chosen', async () => {
    const present = { ...searched, signals: { long_entry: 'crossover(fast_ma, slow_ma) and volume > 0' }, indicators: { ...searched.indicators, vol: 'sma(volume, 20)' }, risk: { stop_loss_pct: 0.05 }, params: { ...searched.params, fast: { ...searched.params.fast, value: 12 } } }
    const { user, dialog, create, sent } = await openDialog(present)
    await user.click(within(dialog).getByRole('radio', { name: 'The rules that were searched, version 1' }))
    const undone = within(within(dialog).getByRole('list', { name: 'Changes that are undone' })).getAllByRole('listitem')
    // The value of a searched parameter is replaced in both cases.
    expect(undone.map((item) => item.textContent)).toEqual([
      'indicators \u203A vol is left out: sma(volume, 20)',
      'signals \u203A long_entry goes from crossover(fast_ma, slow_ma) and volume > 0 back to crossover(fast_ma, slow_ma)',
      'risk \u203A stop_loss_pct goes from 5.00% back to 10.00%',
      'risk \u203A take_profit_pct comes back: 30.00%',
    ])
    await user.click(create)
    await waitFor(() => expect(sent()).toMatchObject({ params: best, base: 'searched' }))
  })

  it('leaves only the searched rules when the present ones do not have the parameters', async () => {
    const { dialog, create, user, sent } = await openDialog({ ...searched, params: { slow: searched.params.slow }, signals: { long_entry: 'close > slow_ma' } })
    const present = within(dialog).getByRole('radio', { name: 'The present rules, version 2' })
    expect(present).toBeDisabled()
    expect(present).toHaveAccessibleDescription('Not possible: fast is not a parameter of version 2.')
    expect(within(dialog).getByRole('list', { name: 'Changes that are undone' })).toHaveTextContent('params \u203A fast comes back')
    await user.click(create)
    await waitFor(() => expect(sent()).toMatchObject({ base: 'searched' }))
  })

  it('asks nothing when only values of the searched parameters have changed', async () => {
    const { dialog } = await openDialog({ ...searched, params: { ...searched.params, slow: { ...searched.params.slow, value: 35 } } })
    expect(within(dialog).queryByRole('radiogroup')).not.toBeInTheDocument()
  })
})
