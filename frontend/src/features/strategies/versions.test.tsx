import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { mockApi } from '../trade/testing'
import { StrategyPicker, usePickedSpec, type PickedStrategy } from './StrategyPicker'
import { VersionHistory } from './VersionHistory'

afterEach(() => vi.unstubAllGlobals())

const version = (number: number) => ({ version: number, note: '', source: 'user', created_at: '2026-01-02T10:00:00Z', spec: { name: `Spec ${number}` } })

/** A strategy with 130 versions behind a route that returns at most 100 of them. */
function mockVersions() {
  mockApi((call) => {
    if (call.path === '/strategies') return { body: { items: [{ id: 4, name: 'Trend' }], next_cursor: null } }
    if (call.path === '/strategies/4') return { body: { id: 4, name: 'Trend', version: 130, spec: { name: 'Spec 130' } } }
    if (call.path === '/strategies/4/versions') {
      const before = Number(call.query.get('cursor') ?? 131)
      const items = Array.from({ length: Math.min(100, before - 1) }, (_, index) => version(before - 1 - index))
      const last = items[items.length - 1]?.version ?? 1
      return { body: { items, next_cursor: last > 1 ? String(last) : null } }
    }
    return undefined
  })
}

function Picker() {
  const [value, setValue] = useState<PickedStrategy>({ strategyId: 4, version: null })
  const picked = usePickedSpec(value)
  return (
    <>
      <StrategyPicker value={value} onChange={setValue} />
      <p>Picked: {picked.spec?.name ?? 'nothing'}</p>
    </>
  )
}

it('offers every version of a strategy, also those beyond the first page', async () => {
  mockVersions()
  renderWithProviders(<Picker />)
  expect(await screen.findByRole('option', { name: 'Version 1' })).toBeInTheDocument()
  expect(screen.getByRole('combobox', { name: 'Version' }).children).toHaveLength(130)
  await userEvent.setup().selectOptions(screen.getByRole('combobox', { name: 'Version' }), '2')
  expect(await screen.findByText('Picked: Spec 2')).toBeInTheDocument()
})

it('shows the older versions of the history on request', async () => {
  mockVersions()
  renderWithProviders(<VersionHistory strategyId={4} currentVersion={130} open onOpenChange={() => {}} onLoad={() => {}} />)
  expect(await screen.findByText('Version 31')).toBeInTheDocument()
  expect(screen.queryByText('Version 30')).not.toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: 'Show older versions' }))
  expect(await screen.findByText('Version 1')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Show older versions' })).not.toBeInTheDocument()
})
