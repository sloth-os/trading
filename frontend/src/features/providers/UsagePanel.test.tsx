import { screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { UsagePanel } from './UsagePanel'

afterEach(() => vi.unstubAllGlobals())

it.each([
  { says: '250K of 1M', quota: { limit: 1_000_000, used: 250_000, remaining: 750_000 }, hint: /Resets .* Your own providers are not metered\./, meters: 1 },
  { says: 'Unlimited', quota: { limit: 0, used: 250_000, remaining: null }, hint: 'Your own providers are not metered.', meters: 0 },
  { says: 'None', quota: { limit: 0, used: 0, remaining: 0 }, hint: 'The shared models are switched off for your account. Your own providers are not metered.', meters: 0 },
])('says how much of the shared providers a user may use: $says', async ({ says, quota, hint, meters }) => {
  mockApi((call) => (call.path === '/llm/usage' ? { body: { days: 30, start: '2026-03-01T00:00:00Z', end: '2026-03-02T00:00:00Z', totals: {}, buckets: [], quota: { ...quota, resets_at: '2026-03-03T00:00:00Z' } } } : undefined))
  renderRoutes([{ path: '/', element: <UsagePanel /> }])
  const tile = (await screen.findByText('Shared allowance today')).parentElement as HTMLElement
  await waitFor(() => expect(tile).toHaveTextContent(says))
  expect(tile).toHaveTextContent(hint)
  expect(screen.queryAllByRole('meter')).toHaveLength(meters)
})
