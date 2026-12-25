/**
 * The copilot turn as a reducer: stream events in, the visible turn out. Pure, so the same code renders a
 * live turn, a stored history and a test. Text from the model is kept as text (rendered as safe Markdown
 * elsewhere); tool arguments and results are data.
 */
import { counted } from '@/lib/format'

import type { ChatMessage, Proposal } from './api'

export type ToolStatus = 'running' | 'ok' | 'error' | 'canceled'

export type TurnItem =
  | { kind: 'text'; text: string }
  | { kind: 'tool'; callId: string; name: string; arguments: unknown; status: ToolStatus; summary: string; result?: string }
  | { kind: 'proposal'; proposalId: number; proposal: Proposal | null }

export type TurnStatus = 'idle' | 'starting' | 'streaming' | 'done' | 'error' | 'canceled'

export interface TurnProvider {
  id: number | null
  name: string
  demo: boolean
}

export interface TurnUsage {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
}

export interface TurnState {
  status: TurnStatus
  /** What the server is doing before text arrives: `calling_model`, `compacting`. */
  stage: string | null
  items: TurnItem[]
  provider: TurnProvider | null
  /** The model the turn was started on. */
  model: string
  /** The model that served the turn when it differs (a server-side fallback). */
  servedModel: string | null
  stopReason: string | null
  usage: TurnUsage | null
  error: { code: string; message: string } | null
}

export const IDLE_TURN: TurnState = { status: 'idle', stage: null, items: [], provider: null, model: '', servedModel: null, stopReason: null, usage: null, error: null }

export type TurnAction =
  | { type: 'begin' }
  | { type: 'event'; event: string; data: unknown }
  | { type: 'error'; code: string; message: string }
  | { type: 'cancel' }
  | { type: 'reset' }

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

/** Tools that were still running when the turn ended never finished. */
function closeTools(items: TurnItem[]): TurnItem[] {
  return items.some((item) => item.kind === 'tool' && item.status === 'running') ? items.map((item) => (item.kind === 'tool' && item.status === 'running' ? { ...item, status: 'canceled' as const } : item)) : items
}

function isOver(status: TurnStatus): boolean {
  return status === 'done' || status === 'error' || status === 'canceled' || status === 'idle'
}

function applyEvent(state: TurnState, event: string, payload: unknown): TurnState {
  const data = record(payload)
  switch (event) {
    case 'message.start': {
      const provider = record(data.provider)
      return { ...state, status: 'streaming', model: text(data.model), provider: { id: typeof provider.id === 'number' ? provider.id : null, name: text(provider.name) || text(data.provider), demo: provider.demo === true } }
    }
    case 'status':
      return { ...state, status: 'streaming', stage: text(data.stage) || null }
    case 'text.delta': {
      const delta = text(data.text)
      if (!delta) return state
      const last = state.items[state.items.length - 1]
      const items = last?.kind === 'text' ? [...state.items.slice(0, -1), { ...last, text: last.text + delta }] : [...state.items, { kind: 'text' as const, text: delta }]
      return { ...state, status: 'streaming', stage: null, items }
    }
    case 'tool.start': {
      const callId = text(data.call_id)
      if (state.items.some((item) => item.kind === 'tool' && item.callId === callId)) return state
      return { ...state, status: 'streaming', stage: null, items: [...state.items, { kind: 'tool', callId, name: text(data.name), arguments: data.arguments ?? {}, status: 'running', summary: '' }] }
    }
    case 'tool.end': {
      const callId = text(data.call_id)
      const status: ToolStatus = data.ok === false ? 'error' : 'ok'
      const known = state.items.some((item) => item.kind === 'tool' && item.callId === callId)
      const items = known
        ? state.items.map((item) => (item.kind === 'tool' && item.callId === callId ? { ...item, status, summary: text(data.summary) } : item))
        : [...state.items, { kind: 'tool' as const, callId, name: text(data.name), arguments: {}, status, summary: text(data.summary) }]
      return { ...state, items }
    }
    case 'proposal.created': {
      const proposalId = count(data.id)
      if (proposalId <= 0 || state.items.some((item) => item.kind === 'proposal' && item.proposalId === proposalId)) return state
      return { ...state, items: [...state.items, { kind: 'proposal', proposalId, proposal: payload as Proposal }] }
    }
    case 'usage':
      return { ...state, usage: { input_tokens: count(data.input_tokens), output_tokens: count(data.output_tokens), cache_read_tokens: count(data.cache_read_tokens) } }
    case 'message.end': {
      const stopReason = text(data.stop_reason) || 'end_turn'
      const served = text(data.model)
      return { ...state, status: stopReason === 'canceled' ? 'canceled' : 'done', stage: null, stopReason, servedModel: served && served !== state.model ? served : null, items: closeTools(state.items) }
    }
    case 'error':
      return { ...state, status: 'error', stage: null, items: closeTools(state.items), error: { code: text(data.code) || 'stream_error', message: text(data.message) || 'The answer could not be completed.' } }
    default:
      // An event this client does not know: new server events must not break old clients.
      return state
  }
}

export function reduceTurn(state: TurnState, action: TurnAction): TurnState {
  switch (action.type) {
    case 'begin':
      return { ...IDLE_TURN, status: 'starting' }
    case 'reset':
      return IDLE_TURN
    case 'event':
      // Nothing arrives after the end of a turn (a late chunk after "stop" is dropped).
      return isOver(state.status) ? state : applyEvent(state, action.event, action.data)
    case 'error':
      return isOver(state.status) ? state : { ...state, status: 'error', stage: null, items: closeTools(state.items), error: { code: action.code, message: action.message } }
    case 'cancel':
      return isOver(state.status) ? state : { ...state, status: 'canceled', stage: null, stopReason: 'canceled', items: closeTools(state.items) }
  }
}

export function isTurnActive(state: TurnState): boolean {
  return state.status === 'starting' || state.status === 'streaming'
}

const STAGES: Record<string, string> = { calling_model: 'Asking the model', compacting: 'Summarizing the earlier conversation' }

export function stageLabel(stage: string | null): string {
  if (!stage) return 'Working'
  return STAGES[stage] ?? stage.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

/** Whether the turn ends with something to read. Tool calls alone, or an answer of blanks, are no answer. */
function saysSomething(items: readonly TurnItem[]): boolean {
  const last = items.findLast((item) => item.kind !== 'text' || item.text.trim() !== '')
  return last !== undefined && last.kind !== 'tool'
}

/** A notice for every way a turn can end other than with an answer; null when there is one. */
export function stopNotice(stopReason: string | null, items: readonly TurnItem[]): string | null {
  switch (stopReason) {
    case 'end_turn':
      return saysSomething(items) ? null : 'The model ended here without an answer. Ask once more, or choose another model.'
    case 'refusal':
      return 'The model declined to answer this request.'
    case 'max_tokens':
      return 'The answer was cut off at the output limit.'
    case 'tool_budget':
      return 'Stopped after the maximum number of tool rounds for one message.'
    case 'timeout':
      return 'Stopped: the time limit for one message was reached.'
    case 'canceled':
      return 'Stopped. Completed tool calls are kept.'
    default:
      return null
  }
}

const RESULT_META = new Set(['as_of', 'world_id', 'source'])

function brief(value: unknown): string {
  if (Array.isArray(value)) return counted(value.length, 'item')
  if (typeof value === 'object' && value !== null) return counted(Object.keys(value).length, 'field')
  return String(value)
}

/** One line about a stored tool result (JSON text): the top-level fields, sizes instead of contents. */
export function summarizeResult(content: string): string {
  let parsed: unknown
  try {
    parsed = JSON.parse(content)
  } catch {
    return content.length > 160 ? `${content.slice(0, 160)}…` : content
  }
  const data = record(parsed)
  const error = record(data.error)
  if (typeof error.message === 'string') return error.message
  if (typeof data.error === 'string') return data.error
  const parts = Object.entries(data)
    .filter(([key]) => !RESULT_META.has(key))
    .map(([key, value]) => `${key}: ${brief(value)}`)
  const line = parts.join(', ')
  return line.length > 160 ? `${line.slice(0, 160)}…` : line
}

function proposalIdOf(content: string): number | null {
  try {
    const id = record(JSON.parse(content)).proposal_id
    return typeof id === 'number' ? id : null
  } catch {
    return null
  }
}

export type HistoryEntry =
  | { role: 'user'; id: number; text: string; createdAt: string }
  | { role: 'assistant'; id: number; items: TurnItem[]; stopReason: string; error: string; createdAt: string }

/**
 * Stored messages as the conversation shows them: one entry per user message and one per assistant turn
 * (its text, tool calls with their results, and the proposals those calls created). The context block the
 * platform adds to user messages is not part of what the user wrote and is left out.
 */
export function historyEntries(messages: readonly ChatMessage[]): HistoryEntry[] {
  const entries: HistoryEntry[] = []
  let turn: Extract<HistoryEntry, { role: 'assistant' }> | null = null
  for (const message of [...messages].sort((a, b) => a.seq - b.seq)) {
    if (message.role === 'user') {
      turn = null
      entries.push({ role: 'user', id: message.id, text: message.text, createdAt: message.created_at })
      continue
    }
    if (turn === null) {
      turn = { role: 'assistant', id: message.id, items: [], stopReason: '', error: '', createdAt: message.created_at }
      entries.push(turn)
    }
    const current = turn
    for (const raw of message.parts) {
      const part = record(raw)
      // The platform closes a turn without an answer with a notice; the stop reason or the error says it already.
      if (part.notice === true) continue
      if (part.type === 'text' && text(part.text)) current.items.push({ kind: 'text', text: text(part.text) })
      else if (part.type === 'tool_call') current.items.push({ kind: 'tool', callId: text(part.id), name: text(part.name), arguments: part.args ?? {}, status: 'canceled', summary: '' })
      else if (part.type === 'tool_result') {
        const callId = text(part.tool_call_id)
        const content = text(part.content)
        const index = current.items.findIndex((item) => item.kind === 'tool' && item.callId === callId)
        const done = { status: part.is_error === true ? ('error' as const) : ('ok' as const), summary: summarizeResult(content), result: content }
        const existing = current.items[index]
        if (existing?.kind === 'tool') current.items[index] = { ...existing, ...done }
        else current.items.push({ kind: 'tool', callId, name: text(part.name), arguments: {}, ...done })
        const proposalId = proposalIdOf(content)
        if (proposalId !== null && !current.items.some((item) => item.kind === 'proposal' && item.proposalId === proposalId)) current.items.push({ kind: 'proposal', proposalId, proposal: null })
      }
    }
    if (message.role === 'assistant') {
      // The closing row of a turn carries how it ended; rows that only requested tools say `tool_use`.
      current.stopReason = message.stop_reason === 'tool_use' ? '' : message.stop_reason
      if (message.error) current.error = message.error
    }
  }
  return entries
}
