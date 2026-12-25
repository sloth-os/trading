import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderRoutes } from '@/test/render'

import { BacktestsPage } from '../backtests/BacktestsPage'
import { BotsPage } from '../bots/BotsPage'
import { OptimizationsPage } from '../optimizations/OptimizationsPage'
import { OrdersTable } from '../trade/OrdersTable'
import { makeOrder, mockApi } from '../trade/testing'
import { StrategiesPage } from './StrategiesPage'

afterEach(() => vi.unstubAllGlobals())

const run = { version: 1, tags: [], spec: { name: 'Trend', universe: ['SPY'] }, config: {}, metrics: {}, summary: {}, params: {}, symbols: [], status: 'done', progress: 1, account_id: 12, strategy_id: 3, strategy_version: 1, visibility: 'private', archived: false, description: '', author: 'Bob', created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z' }

it.each<[string, ReactElement, string, string]>([
  ['strategies', <StrategiesPage />, '/strategies', '/'],
  ['shared strategies', <StrategiesPage />, '/strategies/public', '/?tab=gallery'],
  ['backtests', <BacktestsPage />, '/backtests', '/'],
  ['optimizations', <OptimizationsPage />, '/optimizations', '/'],
  ['bots', <BotsPage />, '/deployments', '/'],
  ['orders', <OrdersTable accountId={12} />, '/accounts/12/orders', '/'],
])('the list of %s goes back a page when the last row of a later page is gone', async (_, page, endpoint, path) => {
  let rows = Array.from({ length: 26 }, (_, index) => ({ ...makeOrder({ symbol: `Row ${26 - index}` }), ...run, id: 26 - index, name: `Row ${26 - index}` }))
  mockApi((call) => {
    if (call.path !== endpoint) return { body: { items: [], next_cursor: null } }
    const from = Number(call.query.get('cursor') ?? 0)
    return { body: { items: rows.slice(from, from + 25), next_cursor: from + 25 < rows.length ? String(from + 25) : null } }
  })
  const queryClient = createTestQueryClient()
  renderRoutes([{ path: '/', element: page }], { path, queryClient })
  await screen.findByText('Row 26')
  await userEvent.setup().click(screen.getByRole('button', { name: 'Next' }))
  expect(await screen.findByText('Row 1')).toBeInTheDocument()
  rows = rows.slice(0, 25)
  await act(() => queryClient.invalidateQueries())
  expect(await screen.findByText('Row 26')).toBeInTheDocument()
  await waitFor(() => expect(screen.queryByText(/^Page 2/)).not.toBeInTheDocument())
})
