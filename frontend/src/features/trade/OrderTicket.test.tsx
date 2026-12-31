import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { settingKey, writeSetting } from '@/lib/hooks/useLocalSetting'
import { eventStream } from '@/lib/stream/eventStream'
import { createTestQueryClient, renderWithProviders } from '@/test/render'

import { tradeKeys } from './api'
import { OrderTicket } from './OrderTicket'
import { remarkText } from './remarks'
import { apiError, makeCompetition, makePreview, makeQuote, mockApi, type MockCall, type MockReply } from './testing'
import type { OrderRemark } from './types'
import { buildOrderRequest, EMPTY_TICKET, normalizeTicket, percentToFraction, validateTicket } from './ticket'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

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
    // The server takes no exit that is 100% or more away; a price has no such limit.
    const target = { ...base, bracket: true, takeProfitMode: 'pct' } as const
    expect(validateTicket({ ...target, takeProfit: '1000' })).toEqual({})
    expect(validateTicket({ ...target, takeProfit: '1000.1' }).takeProfit).toMatch(/at most 1,000/)
    expect(validateTicket({ ...target, side: 'sell', takeProfit: '100' }).takeProfit).toMatch(/below 100/)
    expect(validateTicket({ ...target, side: 'sell', takeProfit: '99.9' })).toEqual({})
    expect(validateTicket({ ...base, bracket: true, takeProfit: '150', takeProfitMode: 'price' })).toEqual({})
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

function setup(handler: (call: MockCall) => MockReply | Promise<MockReply>) {
  const calls: MockCall[] = mockApi((call) => {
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
  it('says that the first price is loading', async () => {
    let answer: (value: MockReply) => void = () => {}
    mockApi((call) => (call.path === '/market/quotes' ? new Promise<MockReply>((resolve) => { answer = resolve }) : { body: [] }))
    renderWithProviders(<OrderTicket accountId={12} worldId={1} symbol="AAPL" />)
    expect(await screen.findByText('Loading the price…')).toBeInTheDocument()
    answer({ body: { world_id: 1, quotes: [makeQuote({ price: 180 })], missing: [] } })
    expect(await screen.findByText('$180.00')).toBeInTheDocument()
    expect(screen.queryByText('Loading the price…')).not.toBeInTheDocument()
  })

  it('asks about a symbol when the typing has stopped, and never about its beginnings', async () => {
    const { calls, ticket } = setup((call) => (call.path === '/accounts/12/orders/preview' ? { body: makePreview() } : undefined))
    const priced = () => calls.filter((call) => call.path === '/market/quotes').map((call) => call.query.get('symbols'))
    const previewed = () => new Set(calls.filter((call) => call.path === '/accounts/12/orders/preview').map((call) => (call.body as { symbol: string }).symbol))
    const symbol = within(ticket).getByRole('combobox', { name: /^Symbol/ })
    await within(ticket).findByText('$189.12')
    await userEvent.setup().type(within(ticket).getByLabelText(/^Quantity/), '10')
    await userEvent.setup().clear(symbol)
    await userEvent.setup().type(symbol, 'SYN-REIT')
    await waitFor(() => expect(previewed()).toContain('SYN-REIT'))
    // As slowly as somebody types who looks for every key.
    await userEvent.setup().clear(symbol)
    await userEvent.setup({ delay: 400 }).type(symbol, 'IBM')
    await waitFor(() => expect(previewed()).toContain('IBM'))
    expect(priced()).toEqual(['AAPL', 'SYN-REIT', 'IBM'])
    expect([...previewed()].filter((name) => name !== 'AAPL')).toEqual(['SYN-REIT', 'IBM'])
  }, 15_000)

  it('asks at once about an instrument that was chosen from the list', async () => {
    const calls = mockApi((call) => {
      if (call.path === '/market/search') return { body: [{ symbol: 'SYN-REIT', name: 'Generated Property', exchange: 'SYN', asset_class: 'synthetic', currency: 'USD' }] }
      if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote({ symbol: call.query.get('symbols') ?? '', price: 44 })], missing: [] } }
      return undefined
    })
    const priced = () => calls.filter((call) => call.path === '/market/quotes').map((call) => call.query.get('symbols'))
    function Page() {
      const [symbol, setSymbol] = useState('AAPL')
      return <OrderTicket accountId={12} worldId={1} symbol={symbol} onSymbolChange={setSymbol} />
    }
    renderWithProviders(<Page />)
    const user = userEvent.setup()
    const symbol = screen.getByRole('combobox', { name: /^Symbol/ })
    await user.clear(symbol)
    await user.type(symbol, 'property')
    await user.click(await screen.findByRole('option', { name: /SYN-REIT/ }))
    expect(symbol).toHaveValue('SYN-REIT')
    await waitFor(() => expect(priced()).toContain('SYN-REIT'), { timeout: 500 })
    expect(await screen.findByText('$44.00')).toBeInTheDocument()
    expect(priced()).toEqual(['AAPL', 'SYN-REIT'])
  })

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

  const at = (second: number, price: number) => ({ symbol: 'AAPL', price, change_pct: 0.017, ts: `2026-03-02T15:01:${String(second).padStart(2, '0')}Z`, world_id: 1 })

  it('keeps the message of a failed estimate while prices go on, and shows the estimate when there is one', async () => {
    let available = false
    const { calls, user, ticket } = setup(async (call) => {
      if (call.path !== '/accounts/12/orders/preview') return undefined
      await new Promise((resolve) => setTimeout(resolve, 20)) // long enough for the ticket to be drawn without an answer
      return available ? { body: makePreview() } : apiError(503, 'price_unavailable', 'No price at present.')
    })
    const previews = () => calls.filter((call) => call.path === '/accounts/12/orders/preview').length
    await within(ticket).findByText('$189.12')
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    const message = await within(ticket).findByText('No price at present.', {}, { timeout: 3000 })
    const before = previews()
    const seen: boolean[] = []
    const observer = new MutationObserver(() => seen.push(message.isConnected))
    observer.observe(ticket, { subtree: true, childList: true, characterData: true })
    for (let tick = 1; tick <= 3; tick += 1) {
      act(() => eventStream.dispatch('quote', at(tick, 190 + tick)))
      await within(ticket).findByText(`$${190 + tick}.00`)
      await act(() => new Promise((resolve) => setTimeout(resolve, 60)))
    }
    observer.disconnect()
    expect(seen.length).toBeGreaterThan(0)
    expect(seen).not.toContain(false)
    expect(previews()).toBeGreaterThan(before)
    available = true
    act(() => eventStream.dispatch('quote', at(9, 199)))
    await within(ticket).findByRole('region', { name: 'Order preview' })
    expect(within(ticket).queryByText('No price at present.')).not.toBeInTheDocument()
  })

  it('says that the order could not be checked when nobody answers, and checks it when asked', async () => {
    let reachable = false
    const { calls, user, ticket } = setup((call) => {
      if (call.path !== '/accounts/12/orders/preview') return undefined
      return reachable ? { body: makePreview() } : Promise.reject(new TypeError('Failed to fetch'))
    })
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    const alert = await within(ticket).findByRole('alert', {}, { timeout: 3000 })
    expect(alert).toHaveTextContent('Could not check the orderCould not reach the server. Check your connection and try again.Nothing has been submitted.')
    expect(alert).not.toHaveTextContent(/rejected|may have been/i)
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    expect(submit).toBeDisabled()
    reachable = true
    await user.click(within(alert).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(submit).toBeEnabled())
    expect(within(ticket).queryByText('Nothing has been submitted.')).not.toBeInTheDocument()
    expect(calls.some((call) => call.path === '/accounts/12/orders')).toBe(false)
  })

  it('renews the estimate every minute without a new price, because what it says about the time gets old', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const old = 'The last known trade of AAPL was 6 minutes ago: the order waits for the next one.'
    let warnings: string[] = []
    const { user, ticket } = setup((call) => (call.path === '/accounts/12/orders/preview' ? { body: makePreview({ warnings }) } : undefined))
    await within(ticket).findByText('$189.12')
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    await within(ticket).findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    warnings = [old]
    await act(() => vi.advanceTimersByTimeAsync(60_000))
    expect(await within(ticket).findByText(old)).toBeInTheDocument()
  })

  it('asks for no estimate in a tab nobody looks at', async () => {
    const { calls, user, ticket } = setup((call) => (call.path === '/accounts/12/orders/preview' ? { body: makePreview() } : undefined))
    const previews = () => calls.filter((call) => call.path === '/accounts/12/orders/preview').length
    await within(ticket).findByText('$189.12')
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    await within(ticket).findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    const before = previews()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    act(() => eventStream.dispatch('quote', at(1, 191)))
    await within(ticket).findByText('$191.00')
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)))
    expect(previews()).toBe(before)
    hidden.mockReturnValue(false)
    act(() => void window.dispatchEvent(new Event('visibilitychange')))
    await waitFor(() => expect(previews()).toBe(before + 1))
    hidden.mockRestore()
  })

  it('tells a screen reader the price and the estimate once, not with every new price', async () => {
    let price = 189
    let refusal = {}
    const { user, ticket } = setup((call) => (call.path === '/accounts/12/orders/preview' ? { body: makePreview({ est_price: String(price), est_notional: String(price * 10), ...refusal }) } : undefined))
    const spoken = () => Array.from(ticket.querySelectorAll('[aria-live="polite"], :is([role="status"], [role="alert"]):not([aria-live="off"])')).map((region) => region.textContent)
    await within(ticket).findByText('$189.12')
    expect(spoken().join()).toContain('$189.12')
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    const preview = await within(ticket).findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    expect(spoken().join()).toContain('$1,890.00')
    const before = spoken()
    price = 195
    act(() => eventStream.dispatch('quote', at(1, price)))
    await waitFor(() => expect(preview).toHaveTextContent('$1,950.00'))
    expect(within(ticket).getByText('$195.00', { selector: 'p *' })).toBeInTheDocument()
    expect(spoken()).toEqual(before)
    // Another quantity is another estimate.
    await user.type(within(ticket).getByLabelText(/^Quantity/), '0')
    await waitFor(() => expect(spoken().join()).toContain('$1,950.00'), { timeout: 3000 })
    // A refusal is said, its figures are not said again.
    refusal = { accepted: false, reject_reason: 'insufficient_buying_power', reject_details: { required: '1960.00', available: '100.00' } }
    act(() => eventStream.dispatch('quote', at(2, 196)))
    await waitFor(() => expect(spoken().join()).toContain('would be rejected: insufficient buying power'))
    const refused = spoken()
    refusal = { ...refusal, reject_details: { required: '1970.00', available: '100.00' } }
    act(() => eventStream.dispatch('quote', at(3, 197)))
    await waitFor(() => expect(within(ticket).getByRole('region', { name: 'Order preview' })).toHaveTextContent('$1,970.00'))
    expect(spoken()).toEqual(refused)
  })

  it('renews the estimate when the price moves, and the order can be placed meanwhile', async () => {
    let answer: ((value: MockReply) => void) | undefined
    const { calls, user, ticket } = setup((call) => {
      if (call.path !== '/accounts/12/orders/preview') return undefined
      if (previews() === 1) return { body: makePreview() }
      return new Promise<MockReply>((resolve) => { answer = resolve })
    })
    const previews = () => calls.filter((call) => call.path === '/accounts/12/orders/preview').length
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    await within(ticket).findByText('$189.12')
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })

    const moved = { symbol: 'AAPL', price: 190.5, change_pct: 0.017, ts: '2026-03-02T15:00:20Z' }
    act(() => eventStream.dispatch('quote', { ...moved, world_id: 2 }))
    expect(previews()).toBe(1) // of another world
    act(() => eventStream.dispatch('quote', { ...moved, world_id: 1 }))
    await waitFor(() => expect(answer).toBeDefined())
    expect(within(ticket).getByText('$190.50')).toBeInTheDocument()
    const preview = within(ticket).getByRole('region', { name: 'Order preview' })
    expect(preview).toHaveTextContent('$1,891.40')
    expect(submit).toBeEnabled()
    expect(within(ticket).queryByText(/Checking the order/)).not.toBeInTheDocument()
    answer?.({ body: makePreview({ est_price: '190.55', est_notional: '1905.50' }) })
    await waitFor(() => expect(preview).toHaveTextContent('$1,905.50'))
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
    expect(alert).toHaveTextContent(/^No answer from the simulatorThe order may have been placed: check the order list\. Submitting the same ticket again does not place it twice\.$/)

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

  it.each([
    ['nobody answers it', () => Promise.reject(new TypeError('Failed to fetch'))],
    ['it counts the order in', () => ({ body: makePreview({ accepted: false, reject_reason: 'insufficient_buying_power' }) })],
  ])('keeps the estimate it was submitted with until the outcome is known, whatever a new one says (%s)', async (_, renewed) => {
    let placed = false
    const { calls, user, ticket } = setup((call) => {
      if (call.path === '/accounts/12/orders/preview') return placed ? renewed() : { body: makePreview() }
      if (call.path !== '/accounts/12/orders') return undefined
      if (placed) return { status: 200, body: { id: 346, symbol: 'AAPL', side: 'buy', type: 'market' } }
      placed = true
      return Promise.reject(new TypeError('Failed to fetch'))
    })
    const said = new Set<string>()
    new MutationObserver(() => within(ticket).queryAllByRole('alert').forEach((alert) => said.add(alert.textContent ?? ''))).observe(ticket, { childList: true, subtree: true, characterData: true })
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    await user.type(within(ticket).getByLabelText(/^Quantity/), '10')
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    await user.click(submit)
    expect(await within(ticket).findByText(/may have been placed/)).toBeInTheDocument()
    expect(calls.filter((call) => call.path.endsWith('/preview')).length).toBeGreaterThan(1)
    expect([...said]).toEqual([expect.stringMatching(/^No answer from the simulator/)])
    // The same ticket can be submitted again, which tells what became of it.
    expect(submit).toBeEnabled()
    await user.click(submit)
    expect(await screen.findByText('This order had already been placed')).toBeInTheDocument()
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

  /** Submit an order of account 12, switch to account 13 before the answer, and type another order there. */
  async function switchWhileSubmitting() {
    let answer: (reply: MockReply) => void = () => {}
    mockApi((call) => {
      if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote()], missing: [] } }
      if (call.path.endsWith('/orders/preview')) return { body: makePreview() }
      if (call.path === '/accounts/12/orders') return new Promise<MockReply>((resolve) => { answer = resolve })
      return { body: [] }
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
    const queryClient = createTestQueryClient()
    const invalidated = vi.spyOn(queryClient, 'invalidateQueries')
    renderWithProviders(<Page />, { queryClient })
    const user = userEvent.setup()
    const quantity = screen.getByLabelText(/^Quantity/)
    await user.type(quantity, '10')
    const submit = screen.getByRole('button', { name: 'Buy AAPL' })
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    await user.click(submit)
    await user.click(screen.getByRole('button', { name: 'Other account' }))
    await user.clear(quantity)
    await user.type(quantity, '25')
    return { answer: (reply: MockReply) => answer(reply), quantity, invalidated }
  }

  it('announces the refusal of an order of the account that was left meanwhile', async () => {
    const { answer, quantity } = await switchWhileSubmitting()
    answer(apiError(422, 'market_closed', 'The market is closed.'))
    expect(await screen.findByText('Order rejected')).toBeInTheDocument()
    expect(screen.getByText(/The market is closed\./)).toBeInTheDocument()
    expect(quantity).toHaveValue('25')
  })

  it('keeps what was typed for another account when the order goes through, and refreshes the account of the order', async () => {
    const { answer, quantity, invalidated } = await switchWhileSubmitting()
    answer({ status: 201, body: { id: 345, symbol: 'AAPL', side: 'buy', type: 'market' } })
    expect(await screen.findByText('Order submitted')).toBeInTheDocument()
    expect(quantity).toHaveValue('25')
    expect(invalidated.mock.calls.map(([filters]) => filters?.queryKey)).toContainEqual(tradeKeys.account(12))
  })
})


describe('the rules of a competition in the ticket', () => {
  it('names them before an order is entered, and the largest quantity that is still allowed', async () => {
    mockApi((call) => {
      if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote()], missing: [] } }
      if (call.path === '/competitions/5') return { body: makeCompetition({ rules: { ...makeCompetition().rules, max_position_pct: 0.25, min_price: '5.00' } }) }
      if (call.path !== '/accounts/12/orders/preview') return undefined
      const limit = { max_position_pct: 0.25, max_value: '25000.00', max_qty: '132' }
      const accepted = (call.body as { qty: string }).qty === '10'
      return { body: makePreview({ accepted, reject_reason: accepted ? '' : 'competition_position_too_large', reject_details: accepted ? {} : { max_qty: '132', max_value: '25000.00' }, position_limit: limit }) }
    })
    renderWithProviders(<OrderTicket accountId={12} worldId={1} competitionId={5} symbol="AAPL" />)
    const user = userEvent.setup()
    expect(await screen.findByText(/^Rules of the competition: at most 25% of the equity in one instrument; no purchase or short sale below \$5\.00\.$/)).toBeInTheDocument()
    const quantity = screen.getByLabelText(/^Quantity/)
    await user.type(quantity, '10')
    const preview = await screen.findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    expect(within(preview).getByText('Largest quantity allowed').closest('div')).toHaveTextContent('132')
    await user.type(quantity, '00')
    const alert = await screen.findByRole('alert', {}, { timeout: 3000 })
    expect(alert).toHaveTextContent('The largest quantity you can order now is 132.')
    expect(alert).toHaveTextContent('An order that only reduces a position is always possible.')
  })
})

describe('remarks', () => {
  const large: OrderRemark = { kind: 'concentration', symbol: 'AAPL', share: 0.35, threshold: 0.2 }
  const losing: OrderRemark = { kind: 'losing_position', symbol: 'AAPL', loss: 0.1, avg_cost: '210.13', price: '189.12' }

  beforeEach(() => writeSetting(settingKey('trade.remarks'), null))

  const handler = (remarks: OrderRemark[]) => (call: MockCall) => {
    if (call.path === '/accounts/12/orders/preview') return { body: makePreview({ remarks }) }
    if (call.path === '/accounts/12/orders') return { status: 201, body: { id: 345, symbol: 'AAPL', side: 'buy', type: 'market' } }
    return undefined
  }

  it('come one at a time, the most relevant first, and not again on the same day', async () => {
    const { user, ticket } = setup(handler([large, losing]))
    const quantity = within(ticket).getByLabelText(/^Quantity/)
    const submit = within(ticket).getByRole('button', { name: 'Buy AAPL' })
    await user.type(quantity, '1')
    expect(await within(ticket).findByText(/AAPL would make up 35% of your account/, {}, { timeout: 3000 })).toBeInTheDocument()
    expect(within(ticket).queryByText(/at a loss of 10%/)).not.toBeInTheDocument()
    // It stays while the same order is changed, and does not hold it back.
    await user.type(quantity, '2')
    expect(await within(ticket).findByText(/AAPL would make up 35% of your account/, {}, { timeout: 3000 })).toBeInTheDocument()
    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    await screen.findByText('Order submitted')

    await user.type(quantity, '3')
    expect(await within(ticket).findByText(/at a loss of 10%: average cost \$210\.13, now \$189\.12/, {}, { timeout: 3000 })).toBeInTheDocument()
    expect(within(ticket).queryByText(/AAPL would make up/)).not.toBeInTheDocument()
    await waitFor(() => expect(submit).toBeEnabled())
    await user.click(submit)
    await waitFor(() => expect(quantity).toHaveValue(''))
    await user.type(quantity, '4')
    await waitFor(() => expect(submit).toBeEnabled(), { timeout: 3000 })
    expect(within(ticket).queryByRole('button', { name: 'Do not show such remarks' })).not.toBeInTheDocument()
  })

  it('come again on another day', async () => {
    writeSetting(settingKey('trade.remarks'), JSON.stringify({ day: 'Thu Jan 01 2026', keys: ['12:concentration:AAPL'] }))
    const { user, ticket } = setup(handler([large]))
    await user.type(within(ticket).getByLabelText(/^Quantity/), '1')
    expect(await within(ticket).findByText(/AAPL would make up/, {}, { timeout: 3000 })).toBeInTheDocument()
  })

  it('can be switched off where they appear', async () => {
    mockApi((call) => (call.path === '/market/quotes' ? { body: { world_id: 1, quotes: [makeQuote()], missing: [] } } : handler([large])(call)))
    const setOrderRemarks = vi.fn(async () => {})
    renderWithProviders(<OrderTicket accountId={12} worldId={1} symbol="AAPL" />, { preferences: { setOrderRemarks } })
    const user = userEvent.setup()
    await user.type(screen.getByLabelText(/^Quantity/), '1')
    await user.click(await screen.findByRole('button', { name: 'Do not show such remarks' }, { timeout: 3000 }))
    expect(setOrderRemarks).toHaveBeenCalledWith(false)
    expect(await screen.findByText('Remarks are off')).toBeInTheDocument()
  })

  it('are not shown to a user who has switched them off', async () => {
    mockApi((call) => (call.path === '/market/quotes' ? { body: { world_id: 1, quotes: [makeQuote()], missing: [] } } : handler([large])(call)))
    renderWithProviders(<OrderTicket accountId={12} worldId={1} symbol="AAPL" />, { preferences: { orderRemarks: false } })
    await userEvent.setup().type(screen.getByLabelText(/^Quantity/), '1')
    await screen.findByRole('region', { name: 'Order preview' }, { timeout: 3000 })
    expect(screen.queryByText(/AAPL would make up/)).not.toBeInTheDocument()
  })

  it('state facts with the figures of the user', () => {
    expect(remarkText({ kind: 'winner_sold', symbol: 'AAPL', gain: 0.2, held_days: 1, loser_symbol: 'KO', loser_loss: 0.123, loser_held_days: 45 }, 'USD')).toBe(
      'This order realizes a gain of 20% on AAPL, held for 1 day. You have held KO, at a loss of 12.3%, for 45 days.',
    )
    expect(remarkText({ kind: 'many_round_trips', sessions: 20, round_trips: 14, at_least: true, costs: '150.00', costs_pct: 0.015 }, 'USD')).toBe(
      'You have bought and sold again at least 14 times in the last 20 sessions. Commissions and slippage came to at least $150.00, 1.5% of your account.',
    )
  })
})
