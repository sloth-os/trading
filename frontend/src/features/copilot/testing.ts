/** Test data of the copilot: a proposal as the API sends it. */
import type { Proposal } from './api'

export function makeProposal(overrides: Partial<Proposal> = {}): Proposal {
  return {
    id: 7,
    account_id: 1,
    source_type: 'chat',
    source_id: 'thread:3',
    orders: [
      { action: 'submit', symbol: 'AAPL', side: 'buy', type: 'limit', qty: '10.0', notional: null, limit_price: '187.50', stop_price: null, trail_percent: null, tif: 'gtc', reduce_only: false },
      { action: 'cancel', order_id: 12, symbol: 'MSFT' },
    ],
    rationale: 'Requested in chat: “buy 10 AAPL”.',
    status: 'pending',
    result: {},
    world_ts: '2026-12-18T10:00:00Z',
    expires_at: '2026-12-19T10:00:00Z',
    decided_at: null,
    created_at: '2026-12-18T10:00:00Z',
    ...overrides,
  }
}
