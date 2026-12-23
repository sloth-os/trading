import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { makeAccount, makeOrder, mockApi } from './testing'
import { TradePage } from './TradePage'

afterEach(() => vi.unstubAllGlobals())

it('starts at the newest orders after another account was selected', async () => {
  const calls = mockApi((call) => {
    const id = Number(/^\/accounts\/(\d+)/.exec(call.path)?.[1])
    if (call.path.endsWith('/orders')) return { body: { items: [makeOrder({ account_id: id, symbol: call.query.get('cursor') ? 'OLDEST' : 'NEWEST' })], next_cursor: call.query.get('cursor') ? null : `after-${id}` } }
    if (call.path.endsWith('/positions')) return { body: [] }
    if (/^\/accounts\/\d+$/.test(call.path)) return { body: makeAccount({ id }) }
    return undefined
  })
  function Page() {
    const [accountId, setAccountId] = useState(12)
    return (
      <StaticSelectionProvider value={{ available: true, worldId: 1, accountId }}>
        <button onClick={() => setAccountId(13)}>Other account</button>
        <TradePage />
      </StaticSelectionProvider>
    )
  }
  renderRoutes([{ path: '/trade', element: <Page /> }], { path: '/trade?tab=orders' })
  const user = userEvent.setup()
  const table = () => screen.getByRole('table', { name: 'Orders' })
  await within(table()).findByText('NEWEST')
  await user.click(screen.getByRole('button', { name: /next/i }))
  await within(table()).findByText('OLDEST')

  await user.click(screen.getByRole('button', { name: 'Other account' }))
  await waitFor(() => expect(within(table()).getByText('NEWEST')).toBeInTheDocument())
  const other = calls.filter((call) => call.path === '/accounts/13/orders')
  expect(other.map((call) => call.query.get('cursor'))).toEqual([null])
})

it.each(['live', 'replay'] as const)('takes no order for an account that stands still, and says why and since when: %s', async (worldKind) => {
  const message = 'This account trades at real prices, but the server runs on generated prices now.'
  let still = true
  mockApi((call) => {
    if (call.path.endsWith('/positions')) return { body: [] }
    if (call.path === '/accounts/12') return { body: makeAccount({ world_kind: worldKind, standstill: still ? { kind: 'real', current: 'generated', as_of_ts: '2026-03-02T21:00:00Z', message } : null }) }
    return undefined
  })
  const queryClient = createTestQueryClient()
  const page = (
    <StaticSelectionProvider value={{ available: true, worldId: 1, accountId: 12 }}>
      <TradePage />
    </StaticSelectionProvider>
  )
  renderRoutes([{ path: '/trade', element: page }], { path: '/trade', queryClient })
  expect(await screen.findByText(message)).toBeInTheDocument()
  // The time of a replay is a simulated one, and marked as such.
  expect(within(screen.getByText(/Its figures are those of/)).queryAllByText('sim')).toHaveLength(worldKind === 'replay' ? 1 : 0)
  expect(screen.getByRole('link', { name: 'Accounts' })).toHaveAttribute('href', '/simulator/accounts')
  expect(screen.queryByRole('form', { name: 'Order ticket' })).not.toBeInTheDocument()

  still = false
  await queryClient.invalidateQueries()
  expect(await screen.findByRole('form', { name: 'Order ticket' })).toBeInTheDocument()
  expect(screen.queryByText(message)).not.toBeInTheDocument()
})
