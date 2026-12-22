// A mock of an OpenAI-compatible server: POST /v1/chat/completions (streaming and not) and GET /v1/models.

import { pieces, replyTo, schemaInPrompt, tokens } from './replies.mjs'
import { MockModelServer, Refused } from './server.mjs'

const ERRORS = {
  auth: { type: 'invalid_request_error', code: 'invalid_api_key' },
  rate_limit: { type: 'requests', code: 'rate_limit_exceeded' },
  model: { type: 'invalid_request_error', code: 'model_not_found' },
  not_found: { type: 'invalid_request_error', code: 'unknown_url' },
  unsupported: { type: 'invalid_request_error', code: 'unsupported_parameter' },
  invalid: { type: 'invalid_request_error', code: null },
  server: { type: 'server_error', code: null },
}

export class OpenAIMock extends MockModelServer {
  completionPath = '/v1/chat/completions'
  served = 0

  keyOf(headers) {
    return /^Bearer (.+)$/.exec(headers.authorization ?? '')?.[1] ?? ''
  }

  errorBody(refused) {
    const { type, code } = ERRORS[refused.kind]
    return { error: { message: refused.message, type, param: refused.param, code } }
  }

  unsupportedParameter(name) {
    const advice = name === 'max_tokens' ? " Use 'max_completion_tokens' instead." : ''
    return new Refused(400, 'unsupported', `Unsupported parameter: '${name}' is not supported with this model.${advice}`, { param: name })
  }

  modelList() {
    return { object: 'list', data: this.models.map((id) => ({ id, object: 'model', created: 1_760_000_000, owned_by: 'mock' })) }
  }

  /** What the real API refuses: every tool call must be answered by its own `tool` message, right after it. */
  checkRequest(body) {
    const messages = body.messages
    if (!Array.isArray(messages) || messages.length === 0) throw new Refused(400, 'invalid', "Missing required parameter: 'messages'.", { param: 'messages' })
    let open = []
    for (const [index, message] of messages.entries()) {
      if (message.role === 'tool') {
        if (!open.includes(message.tool_call_id)) throw new Refused(400, 'invalid', `messages[${index}]: 'tool' must follow a message with the tool call it answers.`, { param: 'messages' })
        if (typeof message.content !== 'string') throw new Refused(400, 'invalid', `messages[${index}].content must be a string.`, { param: 'messages' })
        open = open.filter((id) => id !== message.tool_call_id)
        continue
      }
      if (open.length > 0) throw new Refused(400, 'invalid', `Tool calls without a response message: ${open.join(', ')}.`, { param: 'messages' })
      open = (message.tool_calls ?? []).map((call) => call.id)
    }
    if (open.length > 0) throw new Refused(400, 'invalid', `Tool calls without a response message: ${open.join(', ')}.`, { param: 'messages' })
    if (body.response_format?.type === 'json_object' && !/json/i.test(JSON.stringify(messages))) {
      throw new Refused(400, 'invalid', "'messages' must contain the word 'json' to use a 'response_format' of type 'json_object'.", { param: 'messages' })
    }
  }

  neutral(body) {
    const { messages } = body
    const names = new Map(messages.flatMap((message) => message.tool_calls ?? []).map((call) => [call.id, call.function.name]))
    const lastTurn = messages.slice(messages.findLastIndex((message) => message.role !== 'tool') + 1)
    const system = messages.filter((message) => ['system', 'developer'].includes(message.role)).map((message) => message.content).join('\n')
    return {
      message: messages.findLast((message) => message.role === 'user')?.content ?? '',
      results: lastTurn.length > 0 ? lastTurn.map((message) => names.get(message.tool_call_id)) : null,
      tools: (body.tools ?? []).map((tool) => ({ name: tool.function.name, schema: tool.function.parameters })),
      schema: body.response_format?.json_schema?.schema ?? schemaInPrompt(system),
      json: body.response_format?.type === 'json_object',
    }
  }

  async complete(record, response, { declined, cut }) {
    const { body } = record
    this.served += 1
    const id = `chatcmpl-${this.served}`
    const { text, toolCalls } = declined ? { text: '', toolCalls: [] } : replyTo(this.neutral(body), this.known)
    const refusal = declined ? 'I cannot help with that request.' : null
    const calls = toolCalls.map((call, index) => ({ id: `call_${this.served}_${index}`, type: 'function', function: { name: call.name, arguments: JSON.stringify(call.args) } }))
    const finish = calls.length > 0 ? 'tool_calls' : 'stop'
    const prompt = tokens(JSON.stringify(body.messages))
    const completion = tokens(text + JSON.stringify(calls))
    const usage = { prompt_tokens: prompt, completion_tokens: completion, total_tokens: prompt + completion }
    if (!body.stream) {
      const message = { role: 'assistant', content: text || null, refusal, ...(calls.length > 0 ? { tool_calls: calls } : {}) }
      return this.json(record, response, 200, { id, object: 'chat.completion', created: 1_760_000_000, model: body.model, choices: [{ index: 0, message, finish_reason: finish, logprobs: null }], usage })
    }
    const askedForUsage = body.stream_options?.include_usage === true
    const chunk = (choices, extra = {}) => `data: ${JSON.stringify({ id, object: 'chat.completion.chunk', created: 1_760_000_000, model: body.model, choices, ...(askedForUsage ? { usage: null } : {}), ...extra })}`
    const delta = (change, reason = null) => chunk([{ index: 0, delta: change, finish_reason: reason, logprobs: null }])
    const texts = pieces(text, 12).map((content) => delta({ content }))
    const events = [
      delta({ role: 'assistant', content: '' }),
      ...texts,
      ...(refusal ? pieces(refusal, 12).map((piece) => delta({ refusal: piece })) : []),
      ...calls.flatMap((call, index) => [
        delta({ tool_calls: [{ index, id: call.id, type: 'function', function: { name: call.function.name, arguments: '' } }] }),
        ...pieces(call.function.arguments, 16).map((piece) => delta({ tool_calls: [{ index, function: { arguments: piece } }] })),
      ]),
      delta({}, finish),
      ...(askedForUsage ? [chunk([], { usage })] : []),
      'data: [DONE]',
    ]
    return this.stream(record, response, events, cut ? 1 + Math.ceil(texts.length / 2) : undefined)
  }
}
