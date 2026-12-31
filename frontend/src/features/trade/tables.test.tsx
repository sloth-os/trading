import { act, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderRoutes } from '@/test/render'

import { AccountSummary } from './AccountSummary'
import { FillsTable, RoundTripsTable } from './ActivityTables'
import { tradeKeys } from './api'
import { OrdersTable } from './OrdersTable'
import { PositionsTable } from './PositionsTable'
import { apiError, makeAccount, makeFill, makeOrder, makeOrderDetail, makePosition, mockApi, type MockReply } from './testing'
import type { RoundTrip } from './types'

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
    expect(dialog).toHaveTextContent('All other open orders for MSFT are canceled, protective stops included.')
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
    for (const line of [within(symbol as HTMLElement).getByText('5 at $187.50'), within(value as HTMLElement).getByTitle('Unrealized profit and loss').parentElement]) expect(line).toHaveClass('@min-[40rem]:hidden')
    for (const name of ['Quantity', 'Price', 'Unrealized P&L']) expect(screen.getByRole('columnheader', { name })).toHaveClass('hidden', '@min-[40rem]:table-cell')
  })

  it('says why the price of a share is below its quote when its dividend is booked already', async () => {
    mockApi(() => ({ body: [makePosition(), makePosition({ symbol: 'MSFT', dividend_ahead: '12.50' }), makePosition({ symbol: 'NVDA', qty: '-4', dividend_ahead: '-3.00' })] }))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} /> }])
    const row = async (symbol: string) => (await screen.findByRole('link', { name: symbol })).closest('tr') as HTMLElement
    expect(within(await row('AAPL')).queryByText('ex dividend')).toBeNull()
    // Once in the column of the price and once in the line for phones; the style shows one of them.
    for (const [symbol, reason] of [
      ['MSFT', 'The dividend of $12.50 is already in the cash balance, so this price is without it. Quotes contain it until the share trades without it.'],
      ['NVDA', 'The dividend of $3.00 for the shares sold short is already charged, so this price is without it. Quotes contain it until the share trades without it.'],
    ] as const) {
      expect(within(await row(symbol)).getAllByText('ex dividend')).toHaveLength(2)
      expect(within(await row(symbol)).getAllByTitle(reason)).toHaveLength(2)
    }
  })

  it.each([true, false])('says also on a phone that a position without a price is valued at cost (dashboard: %s)', async (compact) => {
    mockApi(() => ({ body: [makePosition({ qty: '80', avg_cost: '209.76', mark: null, market_value: '16780.88', unrealized_pnl: '0.00' })] }))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} compact={compact} /> }])
    const [symbol, , ...others] = (await screen.findByRole('row', { name: /AAPL/ })).querySelectorAll('td')
    const [narrow] = within(symbol as HTMLElement).getAllByTitle('No price available: valued at cost')
    expect(narrow?.parentElement).toHaveTextContent(compact ? /^80 at cost$/ : /^80 at costavg\. \$209\.76$/)
    expect(others.some((cell) => cell.textContent?.startsWith('—'))).toBe(true) // the column of its own in a wide table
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
    expect(within(timeline).getAllByRole('listitem').map((item) => item.textContent)).toEqual([expect.stringMatching(/^Accepted.*Stop-loss of order #344$/), expect.stringMatching(/^Fill.*10 at \$187\.40$/)])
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

  it('offers nothing any more for an order that a reset of the account has erased', async () => {
    let erased = false
    mockApi((call) => {
      if (call.path === '/accounts/12/orders') return { body: { items: erased ? [] : [working], next_cursor: null } }
      if (call.path === '/accounts/12/orders/345') return erased ? apiError(404, 'order_not_found', 'Order not found.') : { body: makeOrderDetail() }
      return undefined
    })
    const queryClient = createTestQueryClient()
    renderRoutes([{ path: '/', element: <OrdersTable accountId={12} /> }], { queryClient })
    await userEvent.setup().click(await screen.findByText('Working', { selector: 'td *' }))
    const drawer = await screen.findByRole('dialog', { name: /Order #345/ })
    await within(drawer).findByRole('button', { name: 'Cancel order' })
    erased = true
    await act(() => queryClient.refetchQueries({ queryKey: tradeKeys.account(12) }))
    expect(await within(drawer).findByText('This order does not exist any more')).toBeInTheDocument()
    expect(within(drawer).queryByRole('button', { name: /Replace|Cancel order|Try again/ })).not.toBeInTheDocument()
  })

  it('says in the timeline in plain words what happened to an order, and why', async () => {
    const happened: [kind: string, data: Record<string, unknown>, said: string][] = [
      ['accepted', { ref_price: '189.12' }, 'Accepted | Reference price $189.12'],
      ['accepted', { leg: 'take_profit', parent: 344 }, 'Accepted | Take-profit of order #344'],
      ['accepted', { reason: 'margin_liquidation' }, 'Accepted | The simulator reduces positions to end a margin call.'],
      ['activated', { entry: '187.4' }, 'Released (entry filled) | Entry price $187.40'],
      ['triggered', { reason: 'stop_gap' }, 'Stop triggered | The first price of the session was beyond the stop.'],
      ['fill', { qty: '10', price: '187.4', realized_pnl: '0.00' }, 'Fill | 10 at $187.40'],
      ['fill', { qty: '2.5', price: '187.4', realized_pnl: '-12.50' }, 'Fill | 2.5 at $187.40, realized \u2212$12.50'],
      ['replaced', { limit_price: { from: '187.50', to: '185.00' } }, 'Replaced | Limit price $187.50 → $185.00'],
      ['replaced', { trail_percent: { from: '0.05', to: '0.08' }, qty: { from: '10', to: '7.5' }, stop_price: { from: null, to: '180.255' } }, 'Replaced | Quantity 10 → 7.5, Stop price $180.255, Trail 5.00% → 8.00%'],
      ['replaced', { reason: 'split', ratio: '4' }, 'Replaced | Stock split, ratio 4'],
      ['canceled', { reason: 'oco' }, 'Canceled | The other exit of the bracket was filled.'],
      ['canceled', { reason: 'user' }, 'Canceled | On request.'],
      ['expired', { reason: 'expired' }, 'Expired | Its time in force ended.'],
      ['rejected', { reason: 'insufficient_buying_power', required: '1960.00', available: '100.00' }, 'Rejected | Insufficient buying power: needed $1,960.00, available $100.00'],
      ['rejected', { reason: 'liquidity_guard', detail: 'price below 1.00' }, 'Rejected | Liquidity guard: price below 1.00'],
      // Of a newer server.
      ['paused', { reason: 'trading_halt' }, 'Paused | Trading halt'],
    ]
    const events = happened.map(([kind, data], index) => ({ id: index + 1, ts: '2026-03-02T15:04:05Z', kind, data }))
    mockApi((call) => (call.path === '/accounts/12/orders' ? { body: { items: [working], next_cursor: null } } : call.path === '/accounts/12/orders/345' ? { body: makeOrderDetail({ events }) } : undefined))
    renderRoutes([{ path: '/', element: <OrdersTable accountId={12} /> }])
    await userEvent.setup().click(await screen.findByText('Working', { selector: 'td *' }))
    const timeline = (await screen.findByRole('heading', { name: 'Status timeline' })).parentElement as HTMLElement
    const said = within(timeline).getAllByRole('listitem').map((item) => item.textContent?.replace(/Mar\s2,\s2026,\s15:04\sUTC/, ' | '))
    expect(said).toEqual(happened.map(([, , text]) => text))
  })

  it('offers "Cancel all" while the account has working orders, wherever in the list they are', async () => {
    let open = 1
    mockApi((call) => {
      if (call.path === '/accounts/12') return { body: makeAccount({ open_orders: open }) }
      if (call.method === 'DELETE') open = 0
      if (call.method === 'DELETE') return { body: { canceled: 1 } }
      // The working order is older than the newest page, which shows closed ones only.
      return call.path === '/accounts/12/orders' ? { body: { items: call.query.get('status') === 'all' ? [rejected] : [], next_cursor: 'older' } } : undefined
    })
    renderRoutes([{ path: '/', element: <OrdersTable accountId={12} /> }])
    const user = userEvent.setup()
    await user.click(await screen.findByRole('radio', { name: 'All' }))
    await screen.findByRole('link', { name: 'MSFT' })
    const cancelAll = screen.getByRole('button', { name: 'Cancel all' })
    await user.click(cancelAll)
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel all orders' }))
    await waitFor(() => expect(cancelAll).not.toBeInTheDocument())
    // The keyboard goes on from there, not from the top of the page.
    expect(document.activeElement).not.toBe(document.body)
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

describe('an answer that is lost', () => {
  /** What was sent may have arrived, so none of the notices claims that nothing happened. */
  const lost: MockReply = { status: 504, body: null }
  const order = makeOrder({ id: 101, status: 'new', type: 'limit', limit_price: '180.00' })

  it.each([
    { action: 'closing a position', press: 'Close AAPL position', confirm: 'Close position', says: 'The order that closes AAPL may have been placed. Look at the positions and the order list before you try again.' },
    { action: 'canceling an order', press: 'Cancel order', confirm: 'Cancel order', says: 'Order #101 may have been canceled. Look at the order list before you try again.' },
    { action: 'canceling all orders', press: 'Cancel all', confirm: 'Cancel all orders', says: 'The orders may have been canceled. Look at the order list before you try again.' },
  ])('leaves open what came of $action', async ({ press, confirm, says }) => {
    mockApi((call) => (call.method !== 'GET' ? lost : call.path.endsWith('/positions') ? { body: [makePosition()] } : { body: { items: [order], next_cursor: null } }))
    renderRoutes([{ path: '/', element: <><PositionsTable accountId={12} /><OrdersTable accountId={12} /></> }])
    const user = userEvent.setup()
    if (press === 'Cancel order') {
      await user.click(await screen.findByRole('button', { name: /^Actions: order 101/ }))
      await user.click(await screen.findByRole('menuitem', { name: press }))
    } else await user.click(await screen.findByRole('button', { name: press }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: confirm }))
    expect(await screen.findByText(says)).toBeInTheDocument()
    expect(screen.getByText('No answer from the simulator')).toBeInTheDocument()
    expect(screen.queryByText(/^Could not/)).not.toBeInTheDocument()
  })

  it('leaves open whether an order was changed, and names a refusal as before', async () => {
    const answers: MockReply[] = [lost, apiError(422, 'invalid_price', 'The limit price must be positive.')]
    mockApi((call) => (call.method !== 'GET' ? answers.shift() : { body: { items: [order], next_cursor: null } }))
    renderRoutes([{ path: '/', element: <OrdersTable accountId={12} /> }])
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: /^Actions: order 101/ }))
    await user.click(await screen.findByRole('menuitem', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')
    await user.clear(within(dialog).getByLabelText('Limit price'))
    await user.type(within(dialog).getByLabelText('Limit price'), '181')
    await user.click(within(dialog).getByRole('button', { name: 'Replace order' }))
    expect(await within(dialog).findByText('The order may have been changed. Look at the order list before you try again.')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Replace order' }))
    expect(await within(dialog).findByText('The limit price must be positive.')).toBeInTheDocument()
    expect(within(dialog).getByText('The order was not replaced')).toBeInTheDocument()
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

describe('FillsTable', () => {
  it('gives the commission below the price where the card has no room for its column, if there is any', async () => {
    mockApi((call) => (call.path === '/accounts/12/fills' ? { body: { items: [makeFill({ commission: '1.25' }), makeFill({ id: 2, symbol: 'MSFT', commission: '0.00' })], next_cursor: null } } : undefined))
    renderRoutes([{ path: '/', element: <FillsTable accountId={12} /> }])
    const line = await screen.findByText(/^fee/)
    expect(line).toHaveTextContent(/^fee \$1\.25$/)
    expect(line).toHaveClass('@min-[56rem]:hidden')
    expect(line.closest('tr')).toHaveTextContent(/AAPL/)
    expect(screen.getByRole('columnheader', { name: 'Commission' })).toHaveClass('hidden', '@min-[56rem]:table-cell')
  })
})

describe('RoundTripsTable', () => {
  const trip: RoundTrip = { symbol: 'SYN-COIN', direction: 'short', qty: '12.34567891', entry_price: '895.32', entry_ts: '2026-03-02T15:04:05Z', exit_price: null, exit_ts: null, holding_seconds: null, fees: '0.00', realized_pnl: '0.00', net_pnl: '0.00', is_open: true }

  it('says on a phone in one line what was traded, how much of it and at what price', async () => {
    mockApi((call) => (call.path === '/accounts/12/trades' ? { body: { items: [trip], next_cursor: null } } : undefined))
    renderRoutes([{ path: '/', element: <RoundTripsTable accountId={12} /> }])
    const line = await screen.findByText('Short 12.34567891 at $895.32')
    expect(line).toHaveClass('@min-[42rem]:hidden')
    for (const name of ['Direction', 'Quantity', 'Entry']) expect(screen.getByRole('columnheader', { name })).toHaveClass('hidden', '@min-[42rem]:table-cell')
  })

  it('gives the fees below the result where the card has no room for their column, if there are any', async () => {
    mockApi((call) => (call.path === '/accounts/12/trades' ? { body: { items: [{ ...trip, symbol: 'AAPL', fees: '2.50', net_pnl: '37.50' }, trip], next_cursor: null } } : undefined))
    renderRoutes([{ path: '/', element: <RoundTripsTable accountId={12} /> }])
    const line = await screen.findByText(/^fees/)
    expect(line).toHaveTextContent(/^fees \$2\.50$/)
    expect(line).toHaveClass('@min-[56rem]:hidden')
    expect(line.closest('tr')).toHaveTextContent(/AAPL/)
    expect(screen.getByRole('columnheader', { name: 'Fees' })).toHaveClass('hidden', '@min-[56rem]:table-cell')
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
