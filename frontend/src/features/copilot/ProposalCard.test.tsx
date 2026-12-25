import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { eventStream } from '@/lib/stream/eventStream'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { apiError, mockApi } from '../trade/testing'
import { proposalKeys, registerCopilotStreamRules, type Proposal } from './api'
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

const card = (id: number) => screen.getByRole('article', { name: `Trade proposal ${id}` })
const button = (name: string, id = 7) => within(card(id)).getByRole('button', { name })

/** The button, as soon as it takes a click: not in the first moment of a card. */
async function ready(name: string, id = 7) {
  await screen.findByRole('article', { name: `Trade proposal ${id}` })
  await waitFor(() => expect(button(name, id)).not.toHaveAttribute('aria-disabled'))
  return button(name, id)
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
    await userEvent.setup().click(await ready(button))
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
    const waiting = card(7)
    expect(within(waiting).getByText('Waiting for your decision')).toBeInTheDocument()
    expect(within(waiting).getByText('Buy 10 AAPL')).toBeInTheDocument()
    expect(within(waiting).getByText('Limit order · limit 187.50 · Good till canceled')).toBeInTheDocument()
    expect(within(waiting).getByText('Cancel order #12 (MSFT)')).toBeInTheDocument()
    expect(within(waiting).getByText(/Requested in chat/)).toBeInTheDocument()
    expect(within(waiting).getByRole('link', { name: 'Copilot conversation' })).toHaveAttribute('href', '/ai/copilot/3')
    expect(within(waiting).getByText(/Nothing has been traded/)).toBeInTheDocument()
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(0)

    await user.click(await ready('Approve and submit order'))
    await waitFor(() => expect(calls.some((call) => call.method === 'POST' && call.path === '/proposals/7/approve')).toBe(true))
    expect(await screen.findByText('Proposal approved')).toBeInTheDocument()

    // The list refetches; the decided proposal shows what happened to each entry and no more buttons.
    view.unmount()
    renderCard(makeProposal({ status: 'executed', result: { entries: [{ index: 0, action: 'submit', status: 'submitted', order_id: 41 }, { index: 1, action: 'cancel', status: 'cancelled' }] } }))
    const decided = card(7)
    expect(within(decided).getByText('Approved and submitted')).toBeInTheDocument()
    expect(within(decided).getByText('Submitted as order #41')).toBeInTheDocument()
    expect(within(decided).getByText('Order canceled')).toBeInTheDocument()
    expect(within(decided).queryByRole('button', { name: /Approve/ })).not.toBeInTheDocument()
    // Of the account the proposal is for, whatever account is selected.
    expect(within(decided).getByRole('link', { name: 'View orders' })).toHaveAttribute('href', '/simulator/accounts/1?tab=orders')
  })

  it('rejects without trading', async () => {
    const user = userEvent.setup()
    const calls = mockApi((call) => (call.method === 'POST' && call.path === '/proposals/7/reject' ? { body: makeProposal({ status: 'rejected' }) } : undefined))
    renderCard(makeProposal())
    await user.click(await ready('Reject'))
    expect(await screen.findByText('Proposal rejected')).toBeInTheDocument()
    expect(calls.filter((call) => call.path.endsWith('/approve'))).toHaveLength(0)
  })

  it('shows the server message when the proposal has expired', async () => {
    const user = userEvent.setup()
    mockApi((call) => (call.path === '/proposals/7/approve' ? apiError(409, 'proposal_expired', 'The proposal has expired.') : undefined))
    renderCard(makeProposal())
    await user.click(await ready('Approve and submit order'))
    expect((await screen.findAllByText(/The proposal has expired\./)).length).toBeGreaterThan(0)
  })

  const REFUSED = { index: 0, action: 'submit', status: 'failed', error: { code: 'insufficient_buying_power', message: 'Insufficient buying power.', details: { required: '1876.00', available: '900.00' } } }

  it('says why an entry of an approved proposal was refused', () => {
    mockApi(() => undefined)
    renderCard(makeProposal({ status: 'failed', result: { entries: [REFUSED, { index: 1, action: 'cancel', status: 'failed' }] } }))
    expect(screen.getByText('Approved, but not submitted')).toBeInTheDocument()
    expect(screen.getByText('Not accepted: Insufficient buying power.')).toBeInTheDocument()
    expect(screen.getByText('Not accepted: The simulator rejected it.')).toBeInTheDocument()
  })

  it.each(['failed', 'executed'] as const)('says it also right after the approval, when the card may be gone (%s)', async (status) => {
    mockApi((call) => (call.path === '/proposals/7/approve' ? { body: makeProposal({ status, result: { entries: [REFUSED, { index: 1, action: 'cancel', status: 'cancelled' }] } }) } : undefined))
    renderCard(makeProposal())
    await userEvent.click(await ready('Approve and submit order'))
    expect(await screen.findByText('The proposal was approved, but not every order was accepted')).toBeInTheDocument()
    expect(screen.getByText('Insufficient buying power.')).toBeInTheDocument()
  })
})

/** A server that keeps proposals; one that is decided leaves the list of waiting ones. */
function serve(ids: number[], perPage = 50) {
  const waiting = [...ids]
  const decided: string[] = []
  const calls = mockApi((call) => {
    const decision = /^\/proposals\/(\d+)\/(approve|reject)$/.exec(call.path)
    if (decision) {
      const id = Number(decision[1])
      decided.push(`${decision[2]} ${id}`)
      waiting.splice(waiting.indexOf(id), 1)
      return { body: makeProposal({ id, status: decision[2] === 'reject' ? 'rejected' : 'executed' }) }
    }
    if (call.path !== '/proposals') return undefined
    const after = call.query.get('cursor')
    const items = waiting.filter((id) => after === null || id < Number(after)).slice(0, perPage)
    const last = items.at(-1)
    return { body: { items: items.map((id) => makeProposal({ id })), next_cursor: last !== undefined && waiting.some((id) => id < last) ? String(last) : null } }
  })
  return { waiting, decided, asked: () => calls.filter((call) => call.path === '/proposals').length }
}

const gone = (id: number) => waitFor(() => expect(screen.queryByRole('article', { name: `Trade proposal ${id}` })).not.toBeInTheDocument())

describe('several proposals', () => {
  it('takes no click on the one that moves up under the pointer before it can be read', async () => {
    const { decided } = serve([9, 8, 7])
    renderRoutes([{ path: '/', element: <ProposalsPage /> }])
    await userEvent.dblClick(await ready('Reject', 9))
    await gone(9)
    // The next card stands where the first one was: the second click of a double click arrives here.
    await userEvent.click(button('Reject', 8))
    await userEvent.click(button('Approve and submit order', 8))
    expect(decided).toEqual(['reject 9'])
    await userEvent.click(await ready('Approve and submit order', 8))
    await gone(8)
    expect(decided).toEqual(['reject 9', 'approve 8'])
  })

  it.each(['Enter', 'a click'])('leaves the focus on the next one, not on its buttons, and on the page after the last one (%s)', async (way) => {
    const { decided } = serve([9, 8])
    renderRoutes([{ path: '/', element: <main id="main" tabIndex={-1}><ProposalsPage /></main> }])
    const press = async (button: HTMLElement) => {
      if (way === 'a click') return userEvent.click(button)
      button.focus()
      await userEvent.keyboard('{Enter}')
    }
    await press(await ready('Reject', 9))
    await gone(9)
    expect(card(8)).toHaveFocus()
    await userEvent.keyboard('{Enter}')
    expect(decided).toEqual(['reject 9'])
    await press(await ready('Reject', 8))
    await gone(8)
    expect(screen.getByRole('main')).toHaveFocus()
  })

  it('goes back a page when the last one of a later page is decided', async () => {
    serve([9, 8, 7], 2)
    renderRoutes([{ path: '/', element: <ProposalsPage /> }])
    await screen.findByRole('article', { name: 'Trade proposal 9' })
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    await userEvent.click(await ready('Reject', 7))
    expect(await screen.findByRole('article', { name: 'Trade proposal 9' })).toBeInTheDocument()
    expect(card(8)).toBeInTheDocument()
    expect(screen.queryByText('Nothing waits for your decision')).not.toBeInTheDocument()
  })

  it('are read again when the clock of a replay world moves, because that ends them', async () => {
    vi.stubGlobal('EventSource', class {
      addEventListener(): void {}
      close(): void {}
    })
    const server = serve([9])
    const queryClient = createTestQueryClient()
    registerCopilotStreamRules()
    eventStream.start(queryClient)
    const clock = (world_id: number) => eventStream.dispatch('world', { world_id, cursor_ts: '2024-01-04T00:00:00Z', status: 'paused' })
    try {
      renderRoutes([{ path: '/', element: <ProposalsPage /> }], { queryClient })
      await screen.findByRole('article', { name: 'Trade proposal 9' })
      const asked = server.asked()
      // The live market moves all the time, and it ends no proposal.
      act(() => clock(1))
      await act(() => new Promise((resolve) => setTimeout(resolve, 100)))
      expect(server.asked()).toBe(asked)
      server.waiting.length = 0
      act(() => clock(2))
      expect(await screen.findByText('Nothing waits for your decision')).toBeInTheDocument()
      // With nothing that waits the clock is of no interest.
      const settled = server.asked()
      act(() => clock(2))
      await act(() => new Promise((resolve) => setTimeout(resolve, 700)))
      expect(server.asked()).toBe(settled)
    } finally {
      eventStream.stop()
    }
  })
})
