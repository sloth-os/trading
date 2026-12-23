import { act, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderRoutes } from '@/test/render'

import { AccountSummary } from './AccountSummary'
import { FillsTable } from './ActivityTables'
import { OrdersTable } from './OrdersTable'
import { PositionsTable } from './PositionsTable'
import { apiError, makeAccount, makeFill, makeOrder, makeOrderDetail, makePosition, mockApi, type MockReply } from './testing'

afterEach(() => vi.unstubAllGlobals())

describe('PositionsTable', () => {
  it('lists positions with signed, arrowed profit and closes one after confirmation', async () => {
    const calls = mockApi((call) => {
      if (call.path === '/accounts/12/positions' && call.method === 'GET') return { body: [makePosition(), makePosition({ symbol: 'MSFT', qty: '-5', market_value: '-2050.00', unrealized_pnl: '-40.25', mark: '410.00', avg_cost: '401.95' })] }
      if (call.path === '/accounts/12/positions/MSFT/close') return { status: 201, body: makeOrder({ id: 400, symbol: 'MSFT', type: 'market' }) }
      return undefined
    })
    const onTrade = vi.fn()
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} onTrade={onTrade} /> }])
    const user = userEvent.setup()
    const table = await screen.findByRole('table', { name: 'Positions' })
    const apple = (await within(table).findByRole('link', { name: 'AAPL' })).closest('tr') as HTMLElement
    expect(apple).toHaveTextContent('$187.50')
    expect(apple).toHaveTextContent('$1,875.00')
    // Sign and arrow, not colour alone.
    expect(apple).toHaveTextContent('\u25B2')
    expect(apple).toHaveTextContent('+$75.00')
    const microsoft = within(table).getByRole('link', { name: 'MSFT' }).closest('tr') as HTMLElement
    expect(microsoft).toHaveTextContent('Short')
    expect(microsoft).toHaveTextContent('\u25BC')
    expect(microsoft).toHaveTextContent('\u2212$40.25')

    await user.click(within(apple).getByRole('button', { name: 'Trade AAPL' }))
    expect(onTrade).toHaveBeenCalledWith('AAPL')

    await user.click(within(microsoft).getByRole('button', { name: 'Close MSFT position' }))
    const dialog = await screen.findByRole('alertdialog').catch(() => screen.findByRole('dialog'))
    expect(dialog).toHaveTextContent('Close the MSFT position?')
    expect(calls.some((call) => call.path.endsWith('/close'))).toBe(false)
    await user.click(within(dialog).getByRole('button', { name: 'Close position' }))
    await waitFor(() => expect(calls.some((call) => call.method === 'POST' && call.path === '/accounts/12/positions/MSFT/close')).toBe(true))
    expect(await screen.findByText('Closing order submitted')).toBeInTheDocument()
  })

  it('gives the keyboard focus back to the row while the order is on its way, and takes no second one', async () => {
    const calls = mockApi((call) => (call.method === 'GET' ? { body: [makePosition(), makePosition({ symbol: 'MSFT' })] } : new Promise<MockReply>(() => {})))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} /> }])
    const user = userEvent.setup()
    const close = await screen.findByRole('button', { name: 'Close MSFT position' })
    close.focus()
    await user.keyboard('{Enter}')
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Close position' }))
    const orders = () => calls.filter((call) => call.method === 'POST')
    await waitFor(() => expect(orders()).toHaveLength(1))
    await waitFor(() => expect(close).toHaveFocus())
    await user.keyboard('{Enter}')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Close AAPL position' })).toBeDisabled()
  })

  it('shows the average cost below the price where the card has no room for its column', async () => {
    mockApi(() => ({ body: [makePosition({ avg_cost: '180.00', mark: '187.50' })] }))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} /> }])
    const [narrow, below] = await screen.findAllByText('avg. $180.00')
    expect(narrow?.closest('td')).toHaveTextContent(/^AAPL/) // narrower still: see below
    expect(below).toHaveClass('@min-[56rem]:hidden')
    expect(below?.closest('td')).toHaveTextContent('$187.50')
    expect(screen.getByRole('columnheader', { name: 'Avg. cost' })).toHaveClass('hidden', '@min-[56rem]:table-cell')
  })

  it('shows quantity, price and profit in two lines on a phone', async () => {
    mockApi(() => ({ body: [makePosition({ qty: '5', avg_cost: '180.00', mark: '187.50', market_value: '937.50', unrealized_pnl: '37.50' })] }))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} compact /> }])
    const [symbol, , , value] = (await screen.findByRole('row', { name: /AAPL/ })).querySelectorAll('td')
    expect(symbol).toHaveTextContent('AAPL5 at $187.50')
    expect(value).toHaveTextContent(/^\$937\.50Unrealized profit and loss: .*up \$37\.50$/)
    for (const line of [within(symbol as HTMLElement).getByText('5 at $187.50'), within(value as HTMLElement).getByTitle('Unrealized profit and loss').parentElement]) expect(line).toHaveClass('@min-[35rem]:hidden')
    for (const name of ['Quantity', 'Price', 'Unrealized P&L']) expect(screen.getByRole('columnheader', { name })).toHaveClass('hidden', '@min-[35rem]:table-cell')
  })

  it('explains the empty state and shows a load failure with its code', async () => {
    mockApi(() => ({ body: [] }))
    const first = renderRoutes([{ path: '/', element: <PositionsTable accountId={12} /> }])
    expect(await screen.findByText('No open positions')).toBeInTheDocument()
    first.unmount()
    mockApi(() => ({ status: 503, body: { error: { code: 'simulator_unavailable', message: 'The simulator is not running.' } } }))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} /> }])
    expect(await screen.findByText('The simulator is not running.', {}, { timeout: 4000 })).toBeInTheDocument()
  })
})

describe('OrdersTable', () => {
  const working = makeOrder()
  const rejected = makeOrder({ id: 346, symbol: 'MSFT', type: 'market', limit_price: null, status: 'rejected', reject_reason: 'insufficient_buying_power' })

  it('filters by status, shows the timeline and cancels after confirmation', async () => {
    const detail = makeOrderDetail()
    detail.events[0] = { id: 1, ts: '2026-03-02T15:04:05Z', kind: 'accepted', data: { leg: 'stop_loss', parent: 344 } }
    const calls = mockApi((call) => {
      if (call.path === '/accounts/12/orders' && call.method === 'GET') return { body: { items: call.query.get('status') === 'open' ? [working] : [working, rejected], next_cursor: null } }
      if (call.path === '/accounts/12/orders/345' && call.method === 'GET') return { body: detail }
      if (call.path === '/accounts/12/orders/345' && call.method === 'DELETE') return { body: makeOrder({ status: 'canceled' }) }
      return undefined
    })
    renderRoutes([{ path: '/', element: <OrdersTable accountId={12} /> }])
    const user = userEvent.setup()
    const table = await screen.findByRole('table', { name: 'Orders' })
    const row = (await within(table).findByRole('link', { name: 'AAPL' })).closest('tr') as HTMLElement
    expect(row).toHaveTextContent('Working')
    expect(row).toHaveTextContent('Limit $187.50')
    expect(calls[0]?.query.get('status')).toBe('open')

    await user.click(screen.getByRole('radio', { name: 'All' }))
    const other = (await within(table).findByRole('link', { name: 'MSFT' })).closest('tr') as HTMLElement
    expect(other).toHaveTextContent('Rejected')
    expect(other).toHaveTextContent('Insufficient buying power')

    // Detail drawer with the status timeline.
    await user.click(within(row).getByText('Working'))
    const drawer = await screen.findByRole('dialog', { name: /Order #345/ })
    const timeline = (await within(drawer).findByRole('heading', { name: 'Status timeline' })).parentElement?.querySelector('ol') as HTMLElement
    expect(within(timeline).getAllByRole('listitem').map((item) => item.textContent)).toEqual([expect.stringMatching(/^Accepted.*leg stop loss · parent 344$/), expect.stringContaining('Fill')])
    expect(drawer).toHaveTextContent('10 at $187.40')

    // Cancel asks first.
    await user.click(within(drawer).getByRole('button', { name: 'Cancel order' }))
    const confirm = await screen.findByText('Cancel order #345?')
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
    const dialog = confirm.closest('[role=alertdialog],[role=dialog]') as HTMLElement
    await user.click(within(dialog).getByRole('button', { name: 'Cancel order' }))
    await waitFor(() => expect(calls.some((call) => call.method === 'DELETE' && call.path === '/accounts/12/orders/345')).toBe(true))
    expect(await screen.findByText('Order canceled')).toBeInTheDocument()
  })

  it('replaces a working order with only the changed fields', async () => {
    const calls = mockApi((call) => {
      if (call.path === '/accounts/12/orders' && call.method === 'GET') return { body: { items: [working], next_cursor: null } }
      if (call.path === '/accounts/12/orders/345' && call.method === 'PATCH') return { body: makeOrder({ limit_price: '185.00' }) }
      return undefined
    })
    renderRoutes([{ path: '/', element: <OrdersTable accountId={12} /> }])
    const user = userEvent.setup()
    await screen.findByRole('link', { name: 'AAPL' })
    await user.click(screen.getByRole('button', { name: /Actions: order 345/ }))
    await user.click(await screen.findByRole('menuitem', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog', { name: 'Replace order #345' })
    const submit = within(dialog).getByRole('button', { name: 'Replace order' })
    expect(submit).toBeDisabled()
    const limit = within(dialog).getByLabelText('Limit price')
    await user.clear(limit)
    await user.type(limit, '185.00')
    await user.click(submit)
    await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ limit_price: '185.00' }))
    expect(await screen.findByText('Order replaced')).toBeInTheDocument()
  })
})

describe('changing the account', () => {
  it('never shows the rows of the previous account while the new ones load', async () => {
    let answer = () => {}
    const loaded = new Promise<void>((resolve) => (answer = resolve))
    mockApi(async (call) => {
      if (call.path === '/accounts/12/fills') return { body: { items: [makeFill({ symbol: 'AAPL' })], next_cursor: null } }
      if (call.path === '/accounts/13/fills') {
        await loaded
        return { body: { items: [makeFill({ id: 2, account_id: 13, symbol: 'MSFT' })], next_cursor: null } }
      }
      return undefined
    })
    function Page() {
      const [accountId, setAccountId] = useState(12)
      return (
        <>
          <button onClick={() => setAccountId(13)}>Other account</button>
          <FillsTable accountId={accountId} />
        </>
      )
    }
    renderRoutes([{ path: '/', element: <Page /> }])
    expect(await screen.findByText('AAPL')).toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Other account' }))
    expect(screen.queryByText('AAPL')).not.toBeInTheDocument()
    await act(async () => answer())
    expect(await screen.findByText('MSFT')).toBeInTheDocument()
  })
})

it('keeps the figures of the account on screen when refreshing them failed', async () => {
  let reachable = true
  mockApi((call) => (call.path !== '/accounts/12' ? undefined : reachable ? { body: makeAccount({ equity: '123456.78' }) } : apiError(503, 'unavailable', 'The server is restarting.')))
  const queryClient = createTestQueryClient()
  renderRoutes([{ path: '/', element: <AccountSummary accountId={12} /> }], { queryClient })
  expect(await screen.findByText('$123,456.78')).toBeInTheDocument()
  reachable = false
  await act(() => queryClient.refetchQueries())
  expect(await screen.findByText(/Could not refresh\. Shown as of/)).toBeInTheDocument()
  expect(screen.getByText('$123,456.78')).toBeInTheDocument()
})
