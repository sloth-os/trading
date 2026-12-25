/** Test helpers of the trading slices: a mocked API and sample records. Not imported by application code. */
import { vi } from 'vitest'

import type { AccountDetail, Competition, Fill, Order, OrderDetail, OrderPreview, Position, Quote, World } from './types'

export interface MockCall {
  method: string
  /** Path below `/api/v1`, without the query string. */
  path: string
  query: URLSearchParams
  body: unknown
}

export type MockReply = { status?: number; body: unknown } | undefined

/**
 * Replace `fetch` with a router: the handler gets every API call and answers with a JSON body (status 200
 * unless given). Unhandled calls answer 404. Returns the list of calls made so far.
 */
export function mockApi(handler: (call: MockCall) => MockReply | Promise<MockReply>): MockCall[] {
  const calls: MockCall[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: Request | string | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init)
      const url = new URL(request.url)
      const text = request.method === 'GET' || request.method === 'HEAD' ? '' : await request.text()
      const call: MockCall = { method: request.method, path: url.pathname.replace(/^\/api\/v1/, ''), query: url.searchParams, body: text ? JSON.parse(text) : undefined }
      calls.push(call)
      const reply = (await handler(call)) ?? { status: 404, body: { error: { code: 'not_found', message: `No mock for ${call.method} ${call.path}` } } }
      return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
  return calls
}

export function apiError(status: number, code: string, message: string, details?: Record<string, unknown>): MockReply {
  return { status, body: { error: { code, message, details } } }
}

export function makePosition(overrides: Partial<Position> = {}): Position {
  return { symbol: 'AAPL', qty: '10', cost_basis: '1800.00', avg_cost: '180.00', mark: '187.50', market_value: '1875.00', unrealized_pnl: '75.00', realized_pnl: '0.00', opened_ts: '2026-03-02T14:30:00Z', dividend_ahead: null, ...overrides }
}

export function makeOrder(overrides: Partial<Order> = {}): Order {
  return {
    id: 345,
    account_id: 12,
    symbol: 'AAPL',
    client_order_id: null,
    side: 'buy',
    type: 'limit',
    qty: '10',
    notional: null,
    limit_price: '187.50',
    stop_price: null,
    trail_amount: null,
    trail_percent: null,
    tif: 'gtc',
    status: 'new',
    filled_qty: '0',
    avg_fill_price: null,
    ref_price: '189.12',
    reduce_only: false,
    parent_order_id: null,
    oco_group: null,
    reject_reason: '',
    source: 'user',
    source_ref: '',
    note: '',
    submitted_ts: '2026-03-02T15:04:05Z',
    expires_ts: null,
    closed_ts: null,
    legs: [],
    ...overrides,
  }
}

export function makeFill(overrides: Partial<Fill> = {}): Fill {
  return { id: 1, order_id: 345, account_id: 12, symbol: 'AAPL', side: 'buy', qty: '10', price: '187.40', notional: '1874.00', commission: '1.00', realized_pnl: '0.00', ts: '2026-03-03T14:30:00Z', market_ts: null, ...overrides }
}

export function makeOrderDetail(overrides: Partial<OrderDetail> = {}): OrderDetail {
  return {
    ...makeOrder(),
    events: [
      { id: 1, ts: '2026-03-02T15:04:05Z', kind: 'accepted', data: { ref_price: '189.12' } },
      { id: 2, ts: '2026-03-03T14:30:00Z', kind: 'fill', data: { qty: '10', price: '187.40' } },
    ],
    fills: [makeFill()],
    ...overrides,
  }
}

export function makePreview(overrides: Partial<OrderPreview> = {}): OrderPreview {
  return {
    accepted: true,
    reject_reason: '',
    reject_details: {},
    symbol: 'AAPL',
    ref_price: '189.12',
    est_price: '189.14',
    est_qty: '10',
    est_notional: '1891.40',
    est_commission: '1.00',
    est_cash_effect: '-1892.40',
    buying_power_before: '100000.00',
    buying_power_after: '98069.77',
    executes: 'next_quote',
    warnings: [],
    position_limit: null,
    remarks: [],
    ...overrides,
  }
}

export function makeQuote(overrides: Partial<Quote> = {}): Quote {
  return { symbol: 'AAPL', price: 189.12, bid: 189.1, ask: 189.14, open: 188, high: 190, low: 187.5, prev_close: 187.25, volume: 1_000_000, change: 1.87, change_pct: 0.01, ts: '2026-03-02T15:00:00Z', observed_at: '2026-03-02T15:00:01Z', market_state: 'regular', source: 'synthetic', delayed: false, ...overrides }
}

export function makeWorld(overrides: Partial<World> = {}): World {
  return { id: 2, kind: 'replay', name: 'Time machine', status: 'paused', phase: 'idle', data_mode: 'synthetic', calendar: 'XNYS', now_ts: '2024-01-03T21:00:00Z', last_session: '2024-01-03', start: '2024-01-02', end: null, speed: 1, owned: true, can_control: true, competition_id: null, created_at: '2026-03-01T10:00:00Z', ...overrides }
}

export function makeCompetition(overrides: Partial<Competition> = {}): Competition {
  return {
    id: 5,
    name: 'Spring cup',
    description: '',
    market: 'generated',
    visibility: 'private',
    state: 'running',
    rules: { account_kind: 'cash', starting_cash: '100000.00', settings: {}, symbols: null, allow_bots: true, allow_agents: true, late_join: false, max_position_pct: null, min_price: null, min_trades: 0, rank_by: 'return' },
    world_id: 2,
    now_ts: '2024-01-03T21:00:00Z',
    start_at: null,
    end_at: null,
    first_session: '2024-01-02',
    final_session: '2024-03-28',
    last_session: '2024-01-03',
    members: 2,
    max_members: 100,
    organizer: 'Olivia',
    is_organizer: false,
    can_manage: false,
    is_member: true,
    withdrawn: false,
    account_id: 12,
    finished_at: null,
    created_at: '2026-03-01T10:00:00Z',
    ...overrides,
  }
}

export function makeAccount(overrides: Partial<AccountDetail> = {}): AccountDetail {
  return {
    id: 12,
    world_id: 1,
    world_kind: 'live',
    world_now_ts: '2026-03-02T15:00:00Z',
    name: 'Practice',
    kind: 'cash',
    currency: 'USD',
    status: 'active',
    is_public: false,
    competition_id: null,
    starting_cash: '100000.00',
    net_deposits: '100000.00',
    cash: '98125.00',
    equity: '100075.00',
    buying_power: '98125.00',
    reserved: '0.00',
    long_value: '1875.00',
    short_value: '0.00',
    unrealized_pnl: '75.00',
    realized_pnl: '0.00',
    fees_paid: '0.00',
    dividends: '0.00',
    financing: '0.00',
    net_pnl: '75.00',
    total_return: 0.00075,
    initial_requirement: '0.00',
    maintenance_requirement: '0.00',
    margin_call: false,
    margin_call_since_ts: null,
    stale_symbols: [],
    open_orders: 0,
    positions_count: 1,
    reset_count: 0,
    blown_up_count: 0,
    settings: {},
    automation: null,
    price_kind: 'real',
    standstill: null,
    created_at: '2026-03-01T10:00:00Z',
    positions: [makePosition()],
    ...overrides,
  }
}
