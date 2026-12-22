// A mock of a Claude-compatible server: POST /v1/messages (streaming and not) and GET /v1/models.

import { createHash } from 'node:crypto'

import { pieces, replyTo, schemaInPrompt, tokens } from './replies.mjs'
import { MockModelServer, Refused } from './server.mjs'

const ERROR_TYPES = {
  auth: 'authentication_error',
  rate_limit: 'rate_limit_error',
  model: 'not_found_error',
  not_found: 'not_found_error',
  unsupported: 'invalid_request_error',
  invalid: 'invalid_request_error',
  server: 'api_error',
}
/** Current Claude models answer these with a 400. */
const SAMPLING_PARAMETERS = ['temperature', 'top_p', 'top_k']

const signatureOf = (thinking) => createHash('sha256').update(`mock:${thinking}`).digest('base64')
const invalid = (message) => new Refused(400, 'invalid', message)
const blocksOf = (message) => (typeof message.content === 'string' ? [{ type: 'text', text: message.content }] : message.content)

export class ClaudeMock extends MockModelServer {
  completionPath = '/v1/messages'
  served = 0

  constructor(options) {
    super(options)
    for (const name of SAMPLING_PARAMETERS) this.rejected.add(name)
  }

  keyOf(headers) {
    return headers['x-api-key'] ?? /^Bearer (.+)$/.exec(headers.authorization ?? '')?.[1] ?? ''
  }

  errorBody(refused) {
    return { type: 'error', error: { type: ERROR_TYPES[refused.kind], message: refused.message }, request_id: `req_mock_${this.requests.length}` }
  }

  unsupportedParameter(name) {
    return new Refused(400, 'unsupported', `${name}: this model does not support this parameter.`)
  }

  modelList() {
    const data = this.models.map((id) => ({ type: 'model', id, display_name: id, created_at: '2026-01-01T00:00:00Z' }))
    return { data, has_more: false, first_id: data[0]?.id ?? null, last_id: data.at(-1)?.id ?? null }
  }

  /**
   * What the real API refuses: a missing output limit, turns that do not alternate, tool results that are
   * not all in the user turn right after the calls, and thinking blocks that were edited.
   */
  checkRequest(body) {
    if (!Number.isInteger(body.max_tokens)) throw invalid('max_tokens: Field required')
    if (!Array.isArray(body.messages) || body.messages.length === 0) throw invalid('messages: at least one message is required')
    let open = []
    let previous = 'assistant'
    for (const [index, message] of body.messages.entries()) {
      if (message.role === previous || !['user', 'assistant'].includes(message.role)) throw invalid(`messages.${index}: roles must alternate between "user" and "assistant", starting with "user"`)
      previous = message.role
      const blocks = blocksOf(message)
      const answered = blocks.filter((block) => block.type === 'tool_result').map((block) => block.tool_use_id)
      const missing = open.filter((id) => !answered.includes(id))
      if (missing.length > 0) throw invalid(`messages.${index}: \`tool_use\` ids were found without \`tool_result\` blocks immediately after: ${missing.join(', ')}`)
      const unknown = answered.filter((id) => !open.includes(id))
      if (unknown.length > 0) throw invalid(`messages.${index}: unexpected \`tool_use_id\` found in \`tool_result\` blocks: ${unknown.join(', ')}`)
      if (blocks.some((block) => block.type === 'thinking' && block.signature !== signatureOf(block.thinking))) throw invalid(`messages.${index}: Invalid \`signature\` in \`thinking\` block`)
      open = blocks.filter((block) => block.type === 'tool_use').map((block) => block.id)
    }
    if (previous === 'assistant') throw invalid('This model does not support assistant message prefill. The conversation must end with a user message.')
  }

  neutral(body) {
    const last = blocksOf(body.messages.at(-1))
    const calls = new Map(body.messages.flatMap(blocksOf).filter((block) => block.type === 'tool_use').map((block) => [block.id, block.name]))
    const results = last.filter((block) => block.type === 'tool_result').map((block) => calls.get(block.tool_use_id))
    const system = typeof body.system === 'string' ? body.system : (body.system ?? []).map((block) => block.text).join('\n')
    return {
      message: last.filter((block) => block.type === 'text').map((block) => block.text).join('\n'),
      results: results.length > 0 ? results : null,
      tools: (body.tools ?? []).map((tool) => ({ name: tool.name, schema: tool.input_schema })),
      schema: body.output_config?.format?.schema ?? schemaInPrompt(system),
    }
  }

  /** The content blocks of an answer: a thinking block, the text, then one block per tool call. */
  content(reply) {
    const thinking = `Turn ${this.served}: decide between an answer and ${reply.toolCalls.length} tool calls.`
    return [
      { type: 'thinking', thinking, signature: signatureOf(thinking) },
      ...(reply.text ? [{ type: 'text', text: reply.text }] : []),
      ...reply.toolCalls.map((call, index) => ({ type: 'tool_use', id: `toolu_${this.served}_${index}`, name: call.name, input: call.args })),
    ]
  }

  async complete(record, response, { declined, cut }) {
    const { body } = record
    this.served += 1
    const content = declined ? [] : this.content(replyTo(this.neutral(body), this.known))
    const stopReason = declined ? 'refusal' : content.some((block) => block.type === 'tool_use') ? 'tool_use' : 'end_turn'
    const stopDetails = declined ? { type: 'refusal', category: null, explanation: 'The request was declined.' } : null
    const inputTokens = tokens(JSON.stringify([body.system ?? '', body.messages]))
    const outputTokens = tokens(JSON.stringify(content))
    const message = { id: `msg_mock_${this.served}`, type: 'message', role: 'assistant', model: body.model }
    if (!body.stream) {
      return this.json(record, response, 200, { ...message, content, stop_reason: stopReason, stop_sequence: null, stop_details: stopDetails, usage: { input_tokens: inputTokens, output_tokens: outputTokens } })
    }
    const event = (type, data = {}) => `event: ${type}\ndata: ${JSON.stringify({ type, ...data })}`
    const events = [
      event('message_start', { message: { ...message, content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: inputTokens, output_tokens: 1 } } }),
      event('ping'),
      ...content.flatMap((block, index) => this.blockEvents(block, index, event)),
      event('message_delta', { delta: { stop_reason: stopReason, stop_sequence: null, stop_details: stopDetails }, usage: { output_tokens: outputTokens } }),
      event('message_stop'),
    ]
    const texts = events.flatMap((text, index) => (text.includes('"text_delta"') ? [index] : []))
    return this.stream(record, response, events, cut ? texts[Math.ceil(texts.length / 2)] : undefined)
  }

  blockEvents(block, index, event) {
    const delta = (change) => event('content_block_delta', { index, delta: change })
    const [start, deltas] = {
      thinking: () => [
        { type: 'thinking', thinking: '', signature: '' },
        [...pieces(block.thinking, 24).map((thinking) => delta({ type: 'thinking_delta', thinking })), delta({ type: 'signature_delta', signature: block.signature })],
      ],
      text: () => [{ type: 'text', text: '' }, pieces(block.text, 12).map((text) => delta({ type: 'text_delta', text }))],
      tool_use: () => [{ ...block, input: {} }, pieces(JSON.stringify(block.input), 16).map((json) => delta({ type: 'input_json_delta', partial_json: json }))],
    }[block.type]()
    return [event('content_block_start', { index, content_block: start }), ...deltas, event('content_block_stop', { index })]
  }
}
