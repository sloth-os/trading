import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { OrderTicket } from './OrderTicket'
import { apiError, makePreview, makeQuote, mockApi, type MockCall, type MockReply } from './testing'
import { buildOrderRequest, EMPTY_TICKET, normalizeTicket, percentToFraction, validateTicket } from './ticket'

afterEach(() => vi.unstubAllGlobals())

describe('ticket rules', () => {
  it('requires the fields of each order type', () => {
    expect(validateTicket(EMPTY_TICKET)).toEqual({ symbol: 'Choose a symbol.', qty: 'Enter a quantity.' })
    const base = { ...EMPTY_TICKET, symbol: 'AAPL', qty: '10' }
    expect(validateTicket(base)).toEqual({})
    expect(validateTicket({ ...base, type: 'limit' })).toHaveProperty('limitPrice')
    expect(validateTicket({ ...base, type: 'stop_limit', limitPrice: '10' })).toHaveProperty('stopPrice')
    expect(validateTicket({ ...base, type: 'trailing_stop', trailValue: '150' }).trailValue).toMatch(/below 100/)
    expect(validateTicket({ ...base, qty: '0' }).qty).toMatch(/greater than zero/)
    expect(validateTicket({ ...base, bracket: true }).bracket).toMatch(/take-profit or a stop-loss/)
    expect(validateTicket({ ...base, type: 'stop', stopPrice: '5', tif: 'ioc' })).toHaveProperty('tif')
  })

  it('keeps the size mode and time in force consistent with the order type', () => {
    const next = normalizeTicket({ ...EMPTY_TICKET, type: 'stop', sizeMode: 'notional', tif: 'fok' })
    expect(next.sizeMode).toBe('qty')
    expect(next.tif).toBe('day')
  })

  it('builds exact decimal strings, converting percentages to fractions', () => {
    expect(percentToFraction('5')).toBe('0.05')
    expect(percentToFraction('0.1')).toBe('0.001')
    const request = buildOrderRequest({ ...EMPTY_TICKET, symbol: 'aapl', qty: '10.50', type: 'limit', limitPrice: '187.5', tif: 'gtc', bracket: true, takeProfit: '210', takeProfitMode: 'price', stopLoss: '5', stopLossMode: 'pct' }, 'id-1')
    expect(request).toEqual({
      symbol: 'AAPL',
      side: 'buy',
      type: 'limit',
      tif: 'gtc',
      reduce_only: false,
      note: '',
      qty: '10.50',
      limit_price: '187.5',
      bracket: { take_profit: { price: '210' }, stop_loss: { pct: '0.05' } },
      client_order_id: 'id-1',
    })
    expect(buildOrderRequest({ ...EMPTY_TICKET, symbol: 'AAPL', sizeMode: 'notional', notional: '2500' })).toMatchObject({ notional: '2500' })
    expect(buildOrderRequest({ ...EMPTY_TICKET, symbol: 'AAPL', qty: '1', type: 'trailing_stop', trailValue: '2.5' })).toMatchObject({ trail_percent: '0.025' })
    expect(buildOrderRequest({ ...EMPTY_TICKET, symbol: 'AAPL', qty: '1', bracket: true, stopLoss: '3', stopLossMode: 'trail_amount' }).bracket).toEqual({ trailing_stop: { amount: '3' } })
  })
})

function setup(handler: (call: MockCall) => MockReply) {
  const calls = mockApi((call) => {
    if (call.path === '/market/search') return { body: [] }
    if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote()], missing: [] } }
    return handler(call)
  })
  renderWithProviders(<OrderTicket accountId={12} worldId={1} symbol="AAPL" />)
  const user = userEvent.setup()
  const ticket = screen.getByRole('form', { name: 'Order ticket' })
  return { calls, user, ticket }
}

describe('OrderTicket', () => {
  it('shows validation messages instead of submitting an incomplete ticket', async () => {
    const { calls, user, ticket } = setup(() => undefined)
    await user.selectOptions(within(ticket).getByLabelText('Order type'), 'limit')
    await user.click(within(ticket).getByRole('button', { name: 'Buy AAPL' }))
    expect(await within(ticket).findByText('Enter a quantity.')).toBeInTheDocument()
    expect(within(ticket).getByText('Enter a limit price greater than zero.')).toBeInTheDocument()
    expect(calls.some((call) => call.path.includes('/orders'))).toBe(false)
    // An amount of money is offered for market orders only.
    expect(within(ticket).getByRole('radio', { name: 'Amount (USD)' })).toBeDisabled()
  })

  it('previews a valid ticket on the server and submits exactly what was previewed', async () => {
    const { calls, user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') return { body: makePreview() }
      if (call.path === '/accounts/12/orders' && call.method === 'POST') return { status: 201, body: { id: 345, symbol: 'AAPL', side: 'buy', type: 'market' } }
      return undefined
    })
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    const preview = await within(ticket).findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    expect(preview).toHaveTextContent('$1,891.40')
    expect(preview).toHaveTextContent('$1.00')
    expect(preview).toHaveTextContent('\u2212$1,892.40')
    expect(preview).toHaveTextContent('$100,000.00')
    expect(preview).toHaveTextContent('$98,069.77')
    expect(preview).toHaveTextContent('On the next quote')
    const previewCall = calls.find((call) => call.path === '/accounts/12/orders/preview')
    expect(previewCall?.body).toEqual({ symbol: 'AAPL', side: 'buy', type: 'market', tif: 'day', reduce_only: false, note: '', qty: '10' })

    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    expect(await screen.findByText('Order submitted')).toBeInTheDocument()
    const order = calls.find((call) => call.path === '/accounts/12/orders' && call.method === 'POST')
    expect(order?.body).toMatchObject({ symbol: 'AAPL', side: 'buy', type: 'market', qty: '10' })
    expect((order?.body as { client_order_id: string } | undefined)?.client_order_id).toMatch(/^web-/)
    // The ticket is ready for the next order.
    expect(within(ticket).getByLabelText(/^Quantity/)).toHaveValue('')
  })

  it('blocks submission when the preview is refused and says why', async () => {
    const { calls, user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') {
        return { body: makePreview({ accepted: false, reject_reason: 'insufficient_buying_power', reject_details: { required: '117432600.00', available: '200000.00' }, buying_power_after: '100000.00' }) }
      }
      return undefined
    })
    await user.type(within(ticket).getByLabelText(/^Quantity/), '1000000')
    const alert = await within(ticket).findByRole('alert', {}, { timeout: 3000 })
    expect(alert).toHaveTextContent('Order rejected: insufficient buying power')
    expect(alert).toHaveTextContent('Needed $117,432,600.00, available $200,000.00.')
    expect(within(ticket).getByRole('button', { name: 'Buy AAPL' })).toBeDisabled()
    expect(calls.some((call) => call.path === '/accounts/12/orders')).toBe(false)
  })

  it('shows the rejection of the error envelope when the order is refused at submission', async () => {
    const { user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') return { body: makePreview() }
      if (call.path === '/accounts/12/orders') return apiError(422, 'market_closed', 'The market is closed for AAPL until 09:30.', { reject_reason: 'market_closed', order_id: 9 })
      return undefined
    })
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    await within(ticket).findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    const alert = await within(ticket).findByRole('alert')
    expect(alert).toHaveTextContent('Order rejected: market closed')
    expect(alert).toHaveTextContent('The market is closed for AAPL until 09:30.')
    expect(alert).toHaveTextContent('market_closed')
    // The typed order is kept so it can be corrected.
    expect(within(ticket).getByLabelText(/^Quantity/)).toHaveValue('10')
  })

  it('repeats an unanswered submission under the same client order id, so it cannot be placed twice', async () => {
    const replies: MockReply[] = [
      { status: 504, body: null },
      apiError(422, 'market_closed', 'The market is closed.'),
      { status: 201, body: { id: 346, symbol: 'AAPL', side: 'buy', type: 'market' } },
    ]
    const { calls, user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') return { body: makePreview() }
      if (call.path === '/accounts/12/orders') return replies.shift()
      return undefined
    })
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    const sent = () => calls.filter((call) => call.path === '/accounts/12/orders' && call.method === 'POST').map((call) => (call.body as { client_order_id: string }).client_order_id)
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    await user.click(submit)
    // The order may have been placed: the ticket must not claim a rejection.
    const alert = await within(ticket).findByRole('alert')
    expect(alert).toHaveTextContent('No answer from the simulator')
    expect(alert).not.toHaveTextContent('rejected')

    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    expect(await within(ticket).findByText(/Order rejected: market closed/)).toBeInTheDocument()
    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    expect(await screen.findByText('Order submitted')).toBeInTheDocument()
    const [first, second, third] = sent()
    expect(second).toBe(first)
    // A stored rejection is an answer: the next attempt is a new order.
    expect(third).not.toBe(second)
  })

  it('gives a changed ticket its own client order id after an unanswered submission', async () => {
    const { calls, user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') return { body: makePreview() }
      if (call.path === '/accounts/12/orders') return { status: 503, body: null }
      return undefined
    })
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    const quantity = within(ticket).getByLabelText(/^Quantity/)
    const sent = () => calls.filter((call) => call.path === '/accounts/12/orders' && call.method === 'POST').map((call) => (call.body as { client_order_id: string }).client_order_id)
    await user.type(quantity, '1')
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    await user.click(submit)
    await within(ticket).findByRole('alert')
    await user.type(quantity, '0')
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    await user.click(submit)
    await waitFor(() => expect(sent()).toHaveLength(2))
    expect(sent()[1]).not.toBe(sent()[0])
  })

  it('keeps the id of an unanswered order while another ticket is submitted and the page is left', async () => {
    let answered = false
    const calls = mockApi((call) => {
      if (call.path === '/market/search') return { body: [] }
      if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote()], missing: [] } }
      if (call.path.endsWith('/orders/preview')) return { body: makePreview() }
      if (call.path === '/accounts/12/orders') {
        const { qty } = call.body as { qty: string }
        if (qty === '10' && !answered) return { status: 502, body: null }
        return { status: qty === '10' ? 200 : 201, body: { id: qty === '10' ? 345 : 346, symbol: 'AAPL', side: 'buy', type: 'market' } }
      }
      return undefined
    })
    const user = userEvent.setup()
    const sent = () => calls.filter((call) => call.path === '/accounts/12/orders' && call.method === 'POST').map((call) => call.body as { qty: string; client_order_id: string })
    const place = async (qty: string) => {
      const ticket = screen.getByRole('form', { name: 'Order ticket' })
      const quantity = within(ticket).getByLabelText(/^Quantity/)
      await user.clear(quantity)
      await user.type(quantity, qty)
      const before = sent().length
      const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
      await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
      await user.click(submit)
      await waitFor(() => expect(sent()).toHaveLength(before + 1))
    }
    const first = renderWithProviders(<OrderTicket accountId={12} worldId={1} symbol="AAPL" />)
    await place('10')
    expect(await screen.findByText(/The order may have been placed/)).toBeInTheDocument()
    await place('3')
    expect(await screen.findByText('Order submitted')).toBeInTheDocument()
    first.unmount()

    answered = true
    renderWithProviders(<OrderTicket accountId={12} worldId={1} symbol="AAPL" />)
    await place('10')
    expect(await screen.findByText('This order had already been placed')).toBeInTheDocument()
    expect(sent()[2]?.client_order_id).toBe(sent()[0]?.client_order_id)
    // Answered: the same ticket is a new order from here on.
    await place('10')
    expect(sent()[3]?.client_order_id).not.toBe(sent()[0]?.client_order_id)
  }, 20_000)

  it('keeps the id when the repeated attempt is turned away before the order is looked at', async () => {
    const replies: MockReply[] = [{ status: 504, body: null }, apiError(429, 'rate_limited', 'Too many requests.'), { status: 200, body: { id: 345, symbol: 'AAPL', side: 'buy', type: 'market' } }]
    const { calls, user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') return { body: makePreview() }
      if (call.path === '/accounts/12/orders') return replies.shift()
      return undefined
    })
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    const sent = () => calls.filter((call) => call.path === '/accounts/12/orders' && call.method === 'POST').map((call) => (call.body as { client_order_id: string }).client_order_id)
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    for (const attempt of [1, 2, 3]) {
      await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
      await user.click(submit)
      await waitFor(() => expect(sent()).toHaveLength(attempt))
    }
    expect(new Set(sent()).size).toBe(1)
  })

  it('does not show the rejection of one account under another, and keeps the typed order', async () => {
    mockApi((call) => {
      if (call.path === '/market/search') return { body: [] }
      if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote()], missing: [] } }
      if (call.path.endsWith('/orders/preview')) return { body: makePreview() }
      if (call.path === '/accounts/12/orders') return apiError(422, 'market_closed', 'The market is closed.')
      return undefined
    })
    function Page() {
      const [accountId, setAccountId] = useState(12)
      return (
        <>
          <button onClick={() => setAccountId(13)}>Other account</button>
          <OrderTicket accountId={accountId} worldId={1} symbol="AAPL" />
        </>
      )
    }
    renderWithProviders(<Page />)
    const user = userEvent.setup()
    const ticket = screen.getByRole('form', { name: 'Order ticket' })
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    await user.click(submit)
    expect(await within(ticket).findByText(/Order rejected/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Other account' }))
    expect(within(ticket).queryByText(/Order rejected/)).not.toBeInTheDocument()
    expect(within(ticket).getByLabelText(/^Quantity/)).toHaveValue('10')
  })
})
