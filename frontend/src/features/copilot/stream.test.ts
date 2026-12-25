import { describe, expect, it } from 'vitest'

import type { ChatMessage } from './api'
import { historyEntries, IDLE_TURN, isTurnActive, reduceTurn, stopNotice, summarizeResult, type TurnAction, type TurnState } from './stream'

function run(actions: TurnAction[], from: TurnState = IDLE_TURN): TurnState {
  return actions.reduce(reduceTurn, from)
}

const event = (name: string, data: unknown): TurnAction => ({ type: 'event', event: name, data })

const START = event('message.start', { message_id: 5, thread_id: 1, provider: { id: 1, name: 'Demo model (not an LLM)', protocol: 'demo', demo: true }, model: 'demo' })
const PROPOSAL = { id: 9, account_id: 1, source_type: 'chat', source_id: 'thread:1', orders: [{ action: 'submit', symbol: 'AAPL', side: 'buy', type: 'market', qty: '10' }], rationale: 'Requested in chat.', status: 'pending', result: {}, world_ts: null, expires_at: null, decided_at: null, created_at: '2026-12-18T10:00:00Z' }

describe('reduceTurn', () => {
  it('joins text deltas into one text item and starts a new one after a tool call', () => {
    const state = run([
      { type: 'begin' },
      START,
      event('status', { stage: 'calling_model' }),
      event('text.delta', { text: 'Looking ' }),
      event('text.delta', { text: 'that up.' }),
      event('tool.start', { call_id: 'c1', name: 'get_quotes', arguments: { symbols: ['AAPL'] } }),
      event('tool.end', { call_id: 'c1', name: 'get_quotes', ok: true, summary: 'quotes: 1 items' }),
      event('text.delta', { text: 'AAPL trades at 76.14.' }),
    ])
    expect(state.status).toBe('streaming')
    expect(state.provider).toEqual({ id: 1, name: 'Demo model (not an LLM)', demo: true })
    expect(state.stage).toBeNull()
    expect(state.items).toEqual([
      { kind: 'text', text: 'Looking that up.' },
      { kind: 'tool', callId: 'c1', name: 'get_quotes', arguments: { symbols: ['AAPL'] }, status: 'ok', summary: 'quotes: 1 items' },
      { kind: 'text', text: 'AAPL trades at 76.14.' },
    ])
    expect(isTurnActive(state)).toBe(true)
  })

  it('tracks parallel tool calls by id and marks a failed one', () => {
    const state = run([
      { type: 'begin' },
      START,
      event('tool.start', { call_id: 'a', name: 'get_quotes', arguments: {} }),
      event('tool.start', { call_id: 'b', name: 'get_news', arguments: { symbol: 'AAPL' } }),
      event('tool.end', { call_id: 'b', name: 'get_news', ok: false, summary: 'No headlines are available.' }),
    ])
    expect(state.items.map((item) => (item.kind === 'tool' ? [item.callId, item.status] : null))).toEqual([
      ['a', 'running'],
      ['b', 'error'],
    ])
  })

  it('adds a proposal once and finishes with usage and stop reason', () => {
    const state = run([
      { type: 'begin' },
      START,
      event('tool.start', { call_id: 'c1', name: 'place_order', arguments: { symbol: 'AAPL', side: 'buy', quantity: 10 } }),
      event('proposal.created', PROPOSAL),
      event('proposal.created', PROPOSAL),
      event('tool.end', { call_id: 'c1', name: 'place_order', ok: true, summary: 'result: proposal_created' }),
      event('usage', { input_tokens: 100, output_tokens: 20, cache_read_tokens: 0 }),
      event('message.end', { stop_reason: 'end_turn', message_id: 8, model: 'demo' }),
    ])
    expect(state.items.filter((item) => item.kind === 'proposal')).toHaveLength(1)
    expect(state.status).toBe('done')
    expect(state.stopReason).toBe('end_turn')
    expect(state.usage).toEqual({ input_tokens: 100, output_tokens: 20, cache_read_tokens: 0 })
    expect(state.servedModel).toBeNull()
    expect(isTurnActive(state)).toBe(false)
  })

  it('names the serving model when a fallback answered, and reports a refusal as a neutral notice', () => {
    const state = run([{ type: 'begin' }, event('message.start', { message_id: 1, provider: { id: 3, name: 'Claude', demo: false }, model: 'claude-main' }), event('message.end', { stop_reason: 'refusal', model: 'claude-fallback' })])
    expect(state.servedModel).toBe('claude-fallback')
    expect(stopNotice(state.stopReason, state.items)).toMatch(/declined/)
  })

  it('says that a turn ended without an answer, but only when nothing can be read at its end', () => {
    const end = event('message.end', { stop_reason: 'end_turn', model: 'demo' })
    const tool = [event('tool.start', { call_id: 'c1', name: 'get_quotes', arguments: {} }), event('tool.end', { call_id: 'c1', ok: true, summary: 'AAPL' })]
    const notice = (...events: TurnAction[]) => {
      const state = run([{ type: 'begin' }, START, ...events, end])
      return stopNotice(state.stopReason, state.items)
    }
    const none = 'The model ended here without an answer. Ask once more, or choose another model.'
    expect(notice()).toBe(none)
    expect(notice(event('text.delta', { text: ' \n' }))).toBe(none)
    expect(notice(event('text.delta', { text: 'Let me look.' }), ...tool)).toBe(none)
    expect(notice(...tool, event('text.delta', { text: 'It rose.' }))).toBeNull()
    expect(notice(...tool, event('text.delta', { text: 'It rose.' }), event('text.delta', { text: '\n' }))).toBeNull()
    expect(notice(...tool, event('proposal.created', { id: 7 }))).toBeNull()
    // Nothing is said about a turn that goes on.
    expect(stopNotice(null, [])).toBeNull()
  })

  it('keeps what arrived when an error ends the turn and closes running tools', () => {
    const state = run([{ type: 'begin' }, START, event('text.delta', { text: 'Half an ans' }), event('tool.start', { call_id: 'c1', name: 'get_quotes', arguments: {} }), event('error', { code: 'llm_error', message: 'The provider is overloaded.' })])
    expect(state.status).toBe('error')
    expect(state.error).toEqual({ code: 'llm_error', message: 'The provider is overloaded.' })
    expect(state.items[0]).toEqual({ kind: 'text', text: 'Half an ans' })
    expect(state.items[1]).toMatchObject({ kind: 'tool', status: 'canceled' })
    // A request that fails before any event (409 thread_busy) arrives as an `error` action.
    expect(run([{ type: 'begin' }, { type: 'error', code: 'thread_busy', message: 'Another answer is running.' }]).error?.code).toBe('thread_busy')
  })

  it('stops on cancel and ignores events that arrive afterwards', () => {
    const stopped = run([{ type: 'begin' }, START, event('text.delta', { text: 'Partial' }), event('tool.start', { call_id: 'c1', name: 'get_quotes', arguments: {} }), { type: 'cancel' }])
    expect(stopped.status).toBe('canceled')
    expect(stopped.stopReason).toBe('canceled')
    expect(stopped.items[1]).toMatchObject({ status: 'canceled' })
    const later = run([event('text.delta', { text: ' late' }), event('message.end', { stop_reason: 'end_turn' }), { type: 'error', code: 'x', message: 'y' }], stopped)
    expect(later).toBe(stopped)
    // The server may also report the cancellation itself.
    expect(run([{ type: 'begin' }, START, event('message.end', { stop_reason: 'canceled' })]).status).toBe('canceled')
  })

  it('ignores unknown events and resets', () => {
    const state = run([{ type: 'begin' }, START, event('something.new', { a: 1 })])
    expect(state.items).toEqual([])
    expect(reduceTurn(state, { type: 'reset' })).toBe(IDLE_TURN)
  })
})

function message(seq: number, role: ChatMessage['role'], parts: Record<string, unknown>[], extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id: seq, seq, role, text: '', parts, stop_reason: '', usage: {}, error: '', created_at: '2026-12-18T10:00:00Z', ...extra }
}

describe('historyEntries', () => {
  it('groups stored rows into user messages and assistant turns with tool results and proposals', () => {
    const entries = historyEntries([
      message(1, 'user', [{ type: 'text', text: '<context>…</context>', context: true }, { type: 'text', text: 'buy 10 AAPL' }], { text: 'buy 10 AAPL' }),
      message(2, 'assistant', [{ type: 'text', text: 'Preparing the order.' }, { type: 'tool_call', id: 'c1', name: 'place_order', args: { symbol: 'AAPL' } }], { stop_reason: 'tool_use' }),
      message(3, 'tool', [{ type: 'tool_result', tool_call_id: 'c1', name: 'place_order', content: '{"as_of":"2026-12-18","result":"proposal_created","proposal_id":7}', is_error: false }]),
      message(4, 'assistant', [{ type: 'text', text: 'Proposal #7 waits for your approval.' }], { stop_reason: 'end_turn' }),
    ])
    expect(entries).toHaveLength(2)
    expect(entries[0]).toMatchObject({ role: 'user', text: 'buy 10 AAPL' })
    const turn = entries[1]
    if (turn?.role !== 'assistant') throw new Error('expected an assistant turn')
    expect(turn.stopReason).toBe('end_turn')
    expect(turn.items.map((item) => item.kind)).toEqual(['text', 'tool', 'proposal', 'text'])
    expect(turn.items[1]).toMatchObject({ status: 'ok', summary: 'result: proposal_created, proposal_id: 7' })
    expect(turn.items[2]).toMatchObject({ proposalId: 7 })
  })

  it('leaves out closing notices of the platform: how the turn ended is shown already', () => {
    const [, failed, , stopped] = historyEntries([
      message(1, 'user', [{ type: 'text', text: 'hi' }], { text: 'hi' }),
      message(2, 'assistant', [{ type: 'text', text: 'The API key was rejected.', notice: true }], { stop_reason: 'error', error: 'The API key was rejected.' }),
      message(3, 'user', [{ type: 'text', text: 'again' }], { text: 'again' }),
      message(4, 'assistant', [{ type: 'text', text: 'Half an ans' }], { stop_reason: 'canceled' }),
    ])
    expect(failed).toMatchObject({ items: [], stopReason: 'error', error: 'The API key was rejected.' })
    expect(stopped).toMatchObject({ items: [{ kind: 'text', text: 'Half an ans' }], stopReason: 'canceled' })
  })

  it('summarizes results by field and passes error messages through', () => {
    expect(summarizeResult('{"as_of":"x","world_id":1,"quotes":[{"symbol":"AAPL"}],"unavailable":[]}')).toBe('quotes: 1 item, unavailable: 0 items')
    expect(summarizeResult('{"error":{"code":"risk_limit","message":"The order exceeds 10% of equity."}}')).toBe('The order exceeds 10% of equity.')
    expect(summarizeResult('plain text')).toBe('plain text')
  })
})
