import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { makeAccount, makeOrder, makePosition, makeQuote, mockApi } from './testing'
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

/** The page of account 12, which holds two positions. */
function openPage(path: string, still = false) {
  const scrolled = vi.spyOn(Element.prototype, 'scrollIntoView')
  mockApi((call) => {
    if (call.path === '/accounts/12/positions') return { body: [makePosition(), makePosition({ symbol: 'MSFT' })] }
    if (call.path === '/accounts/12/orders') return { body: { items: [makeOrder()], next_cursor: null } }
    if (call.path === '/accounts/12') return { body: makeAccount({ standstill: still ? { kind: 'real', current: 'generated', as_of_ts: '2026-03-02T21:00:00Z', message: 'The account trades at real prices.' } : null }) }
    if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote({ symbol: call.query.get('symbols') ?? '' })], missing: [] } }
    return call.path === '/market/search' ? { body: [] } : undefined
  })
  const page = (
    <StaticSelectionProvider value={{ available: true, worldId: 1, accountId: 12 }}>
      <TradePage />
    </StaticSelectionProvider>
  )
  const { router } = renderRoutes([{ path: '/trade', element: page }], { path })
  /** The parts of the page that were brought into view since the last question. */
  const shown = () => {
    const targets = scrolled.mock.contexts as unknown as Element[]
    scrolled.mockClear()
    return targets
  }
  return { user: userEvent.setup(), shown, address: () => router.state.location.search }
}

it('puts the symbol of a position into the ticket on every click on "Trade", and brings the ticket into view', async () => {
  const { user, shown, address } = openPage('/trade?symbol=AAPL')
  const ticket = await screen.findByRole('form', { name: 'Order ticket' })
  const symbol = within(ticket).getByRole('combobox', { name: /^Symbol/ })
  const quantity = within(ticket).getByLabelText(/^Quantity/)
  // The address names the position already, while another symbol was typed into the ticket.
  await user.clear(symbol)
  await user.type(symbol, 'MSFT')
  expect(within(ticket).getByRole('button', { name: 'Buy MSFT' })).toBeInTheDocument()
  shown()
  await user.click(await screen.findByRole('button', { name: 'Trade AAPL' }))
  expect(symbol).toHaveValue('AAPL')
  expect(within(ticket).getByRole('button', { name: 'Buy AAPL' })).toBeInTheDocument()
  expect(shown().some((element) => element.contains(symbol))).toBe(true)
  expect(quantity).toHaveFocus()
  await user.type(quantity, '5')

  await user.click(screen.getByRole('button', { name: 'Trade MSFT' }))
  expect(symbol).toHaveValue('MSFT')
  expect(quantity).toHaveValue('5')
  expect(address()).toBe('?symbol=MSFT')
  expect(shown().some((element) => element.contains(symbol))).toBe(true)
  expect(quantity).toHaveFocus()
})

it('goes to the amount when "Trade" is clicked in a ticket that is sized by one', async () => {
  const { user } = openPage('/trade')
  const ticket = await screen.findByRole('form', { name: 'Order ticket' })
  await user.click(within(ticket).getByRole('radio', { name: 'Amount (USD)' }))
  await user.click(await screen.findByRole('button', { name: 'Trade AAPL' }))
  expect(within(ticket).getByRole('combobox', { name: /^Symbol/ })).toHaveValue('AAPL')
  expect(within(ticket).getByRole('textbox', { name: /^Amount/ })).toHaveFocus()
})

it('offers no order beside the positions of an account that takes none', async () => {
  openPage('/trade', true)
  expect(await screen.findByText('No orders at present')).toBeInTheDocument()
  expect(await screen.findByRole('link', { name: 'AAPL' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /^(Trade|Close) AAPL/ })).not.toBeInTheDocument()
})

it('shows the working orders of such an account, and offers no change of them', async () => {
  const { user } = openPage('/trade?tab=orders', true)
  expect(await screen.findByText('No orders at present')).toBeInTheDocument()
  await user.click(await screen.findByRole('button', { name: /^Actions: order 345/ }))
  expect((await screen.findAllByRole('menuitem')).map((item) => item.textContent)).toEqual(['Details and timeline'])
  expect(screen.queryByRole('button', { name: 'Cancel all' })).not.toBeInTheDocument()
})

it('says that the accounts could not be loaded instead of "no account", and asks again on request', async () => {
  const retry = vi.fn()
  mockApi(() => undefined)
  const error = new Error('The server is busy.')
  const page = (
    <StaticSelectionProvider value={{ available: true, error, retry }}>
      <TradePage />
    </StaticSelectionProvider>
  )
  renderRoutes([{ path: '/trade', element: page }], { path: '/trade' })
  expect(await screen.findByText('Could not load your accounts')).toBeInTheDocument()
  expect(screen.getByRole('alert')).toHaveTextContent('The server is busy.')
  expect(screen.queryByText(/No account/)).not.toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'Create an account' })).not.toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: 'Try again' }))
  expect(retry).toHaveBeenCalledOnce()
})

it.each(['positions', 'orders', 'fills', 'ledger', 'trades'])('shows placeholders, not empty lists, while the accounts are on their way: %s', async (tab) => {
  const calls = mockApi(() => undefined)
  const page = (
    <StaticSelectionProvider value={{ available: true, loading: true }}>
      <TradePage />
    </StaticSelectionProvider>
  )
  renderRoutes([{ path: '/trade', element: page }], { path: `/trade?tab=${tab}` })
  expect((await screen.findAllByTestId('skeleton-row')).length).toBeGreaterThan(0)
  expect(screen.queryByText(/^No /)).not.toBeInTheDocument()
  expect(screen.queryByRole('form', { name: 'Order ticket' })).not.toBeInTheDocument()
  expect(calls.filter((call) => call.path.startsWith('/accounts'))).toEqual([])
})
