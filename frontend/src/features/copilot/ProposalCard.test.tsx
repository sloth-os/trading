import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderRoutes } from '@/test/render'

import { apiError, mockApi } from '../trade/testing'
import { proposalKeys, type Proposal } from './api'
import { entryHeadline, entryTerms, ProposalCard, proposalEntries } from './ProposalCard'
import { ProposalsPage } from './ProposalsPage'

afterEach(() => vi.unstubAllGlobals())

function makeProposal(overrides: Partial<Proposal> = {}): Proposal {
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

function renderCard(proposal: Proposal) {
  return renderRoutes([{ path: '/', element: <ProposalCard proposal={proposal} showSource /> }])
}

describe('proposal entries', () => {
  it('describes orders exactly as proposed', () => {
    const [submit, cancel] = proposalEntries(makeProposal())
    if (!submit || !cancel) throw new Error('expected two entries')
    expect(entryHeadline(submit)).toBe('Buy 10 AAPL')
    expect(entryTerms(submit)).toEqual(['Limit order', 'limit 187.50', 'Good till canceled'])
    expect(entryHeadline(cancel)).toBe('Cancel order #12 (MSFT)')
    const [notional] = proposalEntries({ orders: [{ action: 'submit', symbol: 'SPY', side: 'sell', type: 'market', qty: null, notional: '500.00', tif: 'day', reduce_only: true }] })
    if (!notional) throw new Error('expected an entry')
    expect(entryHeadline(notional)).toMatch(/^Sell .*500\.00 of SPY$/)
    expect(entryTerms(notional)).toContain('reduces a position only')
  })

  it('shows a trailing distance as a percentage (the API sends a fraction)', () => {
    const [trailing] = proposalEntries({ orders: [{ action: 'submit', symbol: 'SPY', side: 'sell', type: 'trailing_stop', qty: '5', trail_percent: '0.05', tif: 'gtc' }] })
    if (!trailing) throw new Error('expected an entry')
    expect(entryTerms(trailing)).toContain('trail 5.00%')
  })
})

describe('ProposalCard', () => {
  it('names the account and its world, also outside the selected world', async () => {
    mockApi((call) => {
      if (call.path === '/accounts') return { body: { items: [{ id: 1, name: 'Main', world_id: 1 }, { id: 2, name: 'Agent account', world_id: 5 }], next_cursor: null } }
      if (call.path === '/worlds') return { body: { items: [{ id: 1, name: 'Live market' }, { id: 5, name: 'Spring 2020' }], next_cursor: null } }
      return undefined
    })
    renderCard(makeProposal({ account_id: 2 }))
    expect(await screen.findByText('Agent account in Spring 2020 (simulated money)')).toBeInTheDocument()
  })
})

describe('ProposalsPage', () => {
  it.each([
    { button: 'Approve and submit order', path: 'approve', status: 'executed', notice: 'Proposal approved' },
    { button: 'Approve and submit order', path: 'approve', status: 'failed', notice: 'The proposal was approved, but not every order was accepted' },
    { button: 'Reject', path: 'reject', status: 'rejected', notice: 'Proposal rejected' },
  ] as const)('says what became of a decision ($status) when the event stream takes the proposal off the list first', async ({ button, path, status, notice }) => {
    let decided = false
    let answer = () => {}
    const answered = new Promise<void>((resolve) => (answer = resolve))
    mockApi(async (call) => {
      if (call.method === 'POST' && call.path === `/proposals/7/${path}`) {
        decided = true
        await answered
        return { body: makeProposal({ status }) }
      }
      if (call.path === '/proposals') return { body: { items: decided ? [] : [makeProposal()], next_cursor: null } }
      return undefined
    })
    const queryClient = createTestQueryClient()
    renderRoutes([{ path: '/', element: <ProposalsPage /> }], { queryClient })
    await userEvent.setup().click(await screen.findByRole('button', { name: button }))
    await waitFor(() => expect(decided).toBe(true))
    await act(() => queryClient.invalidateQueries({ queryKey: proposalKeys.all }))
    expect(await screen.findByText('Nothing waits for your decision')).toBeInTheDocument()
    answer()
    expect(await screen.findByText(notice)).toBeInTheDocument()
  })
})

describe('ProposalCard', () => {
  it('shows the order details and submits the orders only after approval', async () => {
    const user = userEvent.setup()
    const calls = mockApi((call) => {
      if (call.method === 'POST' && call.path === '/proposals/7/approve') return { body: makeProposal({ status: 'executed', decided_at: '2026-12-18T10:05:00Z', result: { entries: [{ index: 0, action: 'submit', status: 'submitted', order_id: 41 }, { index: 1, action: 'cancel', status: 'cancelled' }], order_ids: [41] } }) }
      return undefined
    })
    const view = renderCard(makeProposal())
    const card = screen.getByRole('article', { name: 'Trade proposal 7' })
    expect(within(card).getByText('Waiting for your decision')).toBeInTheDocument()
    expect(within(card).getByText('Buy 10 AAPL')).toBeInTheDocument()
    expect(within(card).getByText('Limit order · limit 187.50 · Good till canceled')).toBeInTheDocument()
    expect(within(card).getByText('Cancel order #12 (MSFT)')).toBeInTheDocument()
    expect(within(card).getByText(/Requested in chat/)).toBeInTheDocument()
    expect(within(card).getByRole('link', { name: 'Copilot conversation' })).toHaveAttribute('href', '/ai/copilot/3')
    expect(within(card).getByText(/Nothing has been traded/)).toBeInTheDocument()
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(0)

    await user.click(within(card).getByRole('button', { name: 'Approve and submit order' }))
    await waitFor(() => expect(calls.some((call) => call.method === 'POST' && call.path === '/proposals/7/approve')).toBe(true))
    expect(await screen.findByText('Proposal approved')).toBeInTheDocument()

    // The list refetches; the decided proposal shows what happened to each entry and no more buttons.
    view.unmount()
    renderCard(makeProposal({ status: 'executed', result: { entries: [{ index: 0, action: 'submit', status: 'submitted', order_id: 41 }, { index: 1, action: 'cancel', status: 'cancelled' }] } }))
    const decided = screen.getByRole('article', { name: 'Trade proposal 7' })
    expect(within(decided).getByText('Approved and submitted')).toBeInTheDocument()
    expect(within(decided).getByText('Submitted as order #41')).toBeInTheDocument()
    expect(within(decided).getByText('Order canceled')).toBeInTheDocument()
    expect(within(decided).queryByRole('button', { name: /Approve/ })).not.toBeInTheDocument()
    expect(within(decided).getByRole('link', { name: 'View orders' })).toBeInTheDocument()
  })

  it('rejects without trading', async () => {
    const user = userEvent.setup()
    const calls = mockApi((call) => (call.method === 'POST' && call.path === '/proposals/7/reject' ? { body: makeProposal({ status: 'rejected' }) } : undefined))
    renderCard(makeProposal())
    await user.click(screen.getByRole('button', { name: 'Reject' }))
    expect(await screen.findByText('Proposal rejected')).toBeInTheDocument()
    expect(calls.filter((call) => call.path.endsWith('/approve'))).toHaveLength(0)
  })

  it('shows the server message when the proposal has expired', async () => {
    const user = userEvent.setup()
    mockApi((call) => (call.path === '/proposals/7/approve' ? apiError(409, 'proposal_expired', 'The proposal has expired.') : undefined))
    renderCard(makeProposal())
    await user.click(screen.getByRole('button', { name: 'Approve and submit order' }))
    expect((await screen.findAllByText(/The proposal has expired\./)).length).toBeGreaterThan(0)
  })

  it('reports a failed entry of an approved proposal', () => {
    mockApi(() => undefined)
    renderCard(makeProposal({ status: 'failed', result: { entries: [{ index: 0, action: 'submit', status: 'failed', error: 'Insufficient buying power.' }] } }))
    expect(screen.getByText('Approved, but not submitted')).toBeInTheDocument()
    expect(screen.getByText('Not accepted: Insufficient buying power.')).toBeInTheDocument()
  })
})
