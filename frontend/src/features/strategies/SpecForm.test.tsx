import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { focusSpecPath, IssuesProvider } from './fields'
import { STARTER_SPEC } from './spec'
import { SpecForm } from './SpecForm'
import type { Issue, StrategySpec } from './types'

/** The form over a document that is held here; `held()` reads it back. */
function Form({ start, issues }: { start: Partial<StrategySpec>; issues: readonly Issue[] }) {
  const [spec, setSpec] = useState<StrategySpec>({ ...STARTER_SPEC, universe: ['AAPL', 'MSFT'], ...start })
  return (
    <IssuesProvider issues={issues}>
      <SpecForm spec={spec} onChange={setSpec} />
      <output aria-label="Document">{JSON.stringify(spec)}</output>
    </IssuesProvider>
  )
}

function renderForm(start: Partial<StrategySpec>, issues: readonly Issue[] = []) {
  renderWithProviders(<Form start={start} issues={issues} />)
  return userEvent.setup()
}

const held = () => JSON.parse(screen.getByRole('status', { name: 'Document' }).textContent ?? '') as StrategySpec
const field = (path: string) => document.querySelector(`[data-spec-path="${path}"] input`) as HTMLInputElement
const at = (path: string) => path.split('.').slice(1).reduce<unknown>((value, key) => (value as Record<string, unknown>)[key], held())

const ALL = '{Control>}a{/Control}'

describe('a number of the strategy form', () => {
  const signals = { sizing: { method: 'percent_equity', value: 0.25, max_positions: 4 }, params: { level: { value: 1.5, type: 'float', min: -3, max: 3, step: 0.5 } }, risk: { stop_loss_pct: 0.1 } } as const
  const rebalance = { mode: 'rebalance', rebalance: { max_weight: 1, cash_buffer: 0.05, drift_threshold: 0.01 } } as const

  it.each([
    ['another number after Backspace', signals, '$.sizing.max_positions', '{Backspace}8', '8', '8', 8],
    ['a percentage after Backspace', signals, '$.sizing.value', '{Backspace}{Backspace}20', '20', '20', 0.2],
    ['a leading point over the marked number', signals, '$.sizing.value', `${ALL}.5`, '.5', '0.5', 0.005],
    ['a leading minus over the marked number', signals, '$.params.level.value', `${ALL}-1.5`, '-1.5', '-1.5', -1.5],
    ['a leading minus and point after Backspace', signals, '$.params.level.value', '{Backspace}{Backspace}{Backspace}-.5', '-.5', '-0.5', -0.5],
    ['a stop loss below one percent', signals, '$.risk.stop_loss_pct', `${ALL}.75`, '.75', '0.75', 0.0075],
    ['a largest weight after Backspace', rebalance, '$.rebalance.max_weight', '{Backspace}{Backspace}{Backspace}40', '40', '40', 0.4],
    ['a cash buffer over the marked number', rebalance, '$.rebalance.cash_buffer', `${ALL}.5`, '.5', '0.5', 0.005],
    ['a drift threshold after Backspace', rebalance, '$.rebalance.drift_threshold', '{Backspace}3', '3', '3', 0.03],
  ])('holds %s', async (_what, start, path, keys, typed, left, number) => {
    const user = renderForm(start as Partial<StrategySpec>)
    await user.click(field(path))
    await user.keyboard(keys)
    expect(field(path)).toHaveValue(typed)
    await user.tab()
    expect(field(path)).toHaveValue(left)
    expect(at(path)).toBe(number)
  })

  it('stays empty until it is left, and then shows its default', async () => {
    const user = renderForm(signals as Partial<StrategySpec>)
    await user.click(field('$.sizing.max_positions'))
    await user.keyboard('{Backspace}')
    expect(field('$.sizing.max_positions')).toHaveValue('')
    await user.tab()
    expect(field('$.sizing.max_positions')).toHaveValue('5')
  })

  it('that has no default stays empty and is missing in the document, never zero', async () => {
    const user = renderForm(signals as Partial<StrategySpec>)
    await user.click(field('$.params.level.value'))
    await user.keyboard(`${ALL}{Backspace}`)
    await user.tab()
    expect(field('$.params.level.value')).toHaveValue('')
    expect(at('$.params.level.value')).toBeNull()
  })

  it('is left as it is by a look at it', async () => {
    const user = renderForm({ ...signals, sizing: { method: 'percent_equity', value: 1 / 3 } } as Partial<StrategySpec>)
    await user.click(field('$.sizing.value'))
    await user.tab()
    expect(at('$.sizing.value')).toBe(1 / 3)
  })
})

describe('a fixed weight', () => {
  const weighted = { mode: 'rebalance', rebalance: { weighting: 'fixed', weights: { AAPL: 0.5, MSFT: 0.3 } } } as const

  it('goes with its symbol', async () => {
    const user = renderForm(weighted)
    await user.click(screen.getByRole('button', { name: 'Remove MSFT' }))
    expect(held()).toMatchObject({ universe: ['AAPL'], rebalance: { weighting: 'fixed', weights: { AAPL: 0.5 } } })
    expect(held().rebalance?.weights).not.toHaveProperty('MSFT')
  })

  it.each(['fixed', 'equal'] as const)('without its symbol can be removed where the validator points to it (weighting: %s)', async (weighting) => {
    const user = renderForm({ ...weighted, rebalance: { weighting, weights: { AAPL: 0.5, TSLA: 0.1 } } })
    // What "Go to field" does with the path of the issue.
    focusSpecPath(document.body, '$.rebalance.weights.TSLA')
    expect(screen.getByRole('button', { name: 'Remove the weight of TSLA' })).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(held().rebalance?.weights).toEqual({ AAPL: 0.5 })
    expect(screen.queryByText(/is not in the universe/)).not.toBeInTheDocument()
  })
})

it('gives each sizing method a value in its own unit, and the earlier value back', async () => {
  const user = renderForm({ sizing: { method: 'percent_equity', value: 0.25 } })
  const method = screen.getByRole('combobox', { name: 'Method' })
  const value = () => within(document.querySelector('[data-spec-path="$.sizing.value"]') as HTMLElement).getByRole('textbox')
  await user.selectOptions(method, 'Fixed amount')
  expect(value()).toHaveValue('10000')
  expect(held().sizing).toMatchObject({ method: 'fixed_notional', value: 10_000 })
  await user.selectOptions(method, 'Risk based')
  expect(value()).toHaveValue('25')
  await user.selectOptions(method, 'Percent of equity')
  expect(held().sizing).toMatchObject({ method: 'percent_equity', value: 0.25 })
})
