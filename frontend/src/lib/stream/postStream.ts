/**
 * Streaming POST: the copilot, the strategy builder and "explain" answer with `text/event-stream` on the
 * request itself. This helper sends the request with the API's rules (cookies, CSRF header, error envelope)
 * and yields the events as they arrive.
 *
 *   const controller = new AbortController()
 *   for await (const event of postStream('/chat/threads/7/messages', { content }, { signal: controller.signal })) {
 *     if (event.event === 'text.delta') append(event.data.text)
 *   }
 *
 * - A non-2xx answer throws an `ApiError` before the first event. With `changes`, one without any answer says that nobody
 *   knows whether the request arrived (`ApiError.maybeDone`).
 * - An `error` event throws an `ApiError` built from its payload (the server ends the stream after it).
 * - Aborting the signal ends the loop quietly; closing the connection cancels the model request server-side.
 */
import { apiHeaders, buildUrl, failFromResponse, type QueryParams } from '../api/client'
import { ApiError, errorFromBody, networkError } from '../api/errors'
import { createSseParser, type SseMessage } from './sse'

/** Payloads of the streaming-response events of the API design. */
export interface StreamEventMap {
  'message.start': { message_id: number; provider: string; model: string }
  status: { stage: string }
  'text.delta': { text: string }
  'tool.start': { call_id: string; name: string; arguments: unknown }
  'tool.end': { call_id: string; ok: boolean; summary: string }
  'proposal.created': Record<string, unknown>
  draft: { spec: unknown; explanation: string; assumptions: string[]; issues: unknown[] }
  usage: { input_tokens: number; output_tokens: number; cache_read_tokens?: number }
  'message.end': { stop_reason: 'end_turn' | 'max_tokens' | 'refusal' | 'tool_budget' | 'canceled' | (string & {}) }
}

export type StreamEvent = {
  [K in keyof StreamEventMap]: { event: K; data: StreamEventMap[K] }
}[keyof StreamEventMap]

/** An event this client does not know: passed through so new server events do not break old clients. */
export interface UnknownStreamEvent {
  event: string & {}
  data: unknown
}

export interface PostStreamOptions {
  signal?: AbortSignal
  query?: QueryParams
  /** The server keeps something of the request, a message for example. */
  changes?: boolean
  /** Replace `fetch` (tests). */
  fetchImpl?: typeof fetch
}

function parseData(message: SseMessage): unknown {
  try {
    return JSON.parse(message.data)
  } catch {
    return message.data
  }
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

/** Read a `text/event-stream` body into parsed messages. */
export async function* readSse(body: ReadableStream<Uint8Array>, signal?: AbortSignal): AsyncGenerator<SseMessage> {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8')
  const queue: SseMessage[] = []
  const parser = createSseParser((message) => queue.push(message))
  try {
    for (;;) {
      if (signal?.aborted) return
      const { done, value } = await reader.read()
      if (done) break
      parser.feed(decoder.decode(value, { stream: true }))
      while (queue.length > 0) yield queue.shift() as SseMessage
    }
    parser.feed(decoder.decode())
    while (queue.length > 0) yield queue.shift() as SseMessage
  } finally {
    try {
      await reader.cancel()
    } catch {
      // The stream is already closed or errored: nothing to release.
    }
  }
}

export async function* postStream(
  path: string,
  body: unknown,
  options: PostStreamOptions = {},
): AsyncGenerator<StreamEvent | UnknownStreamEvent> {
  const { signal, query, changes = false, fetchImpl = fetch } = options
  let response: Response
  try {
    response = await fetchImpl(buildUrl(path, query), {
      method: 'POST',
      headers: apiHeaders('POST', { 'Content-Type': 'application/json', Accept: 'text/event-stream' }),
      body: JSON.stringify(body ?? {}),
      credentials: 'same-origin',
      signal,
    })
  } catch (error) {
    if (isAbort(error) || signal?.aborted) return
    throw networkError(error, changes)
  }
  if (!response.ok) await failFromResponse(response, changes)
  if (!response.body) throw new ApiError({ status: response.status, code: 'empty_stream', message: 'The server sent no stream.' })

  let answered = false
  try {
    for await (const message of readSse(response.body, signal)) {
      answered = true
      const data = parseData(message)
      if (message.event === 'error') {
        throw errorFromBody(0, { error: data })
      }
      yield { event: message.event, data } as StreamEvent | UnknownStreamEvent
    }
  } catch (error) {
    if (isAbort(error) || signal?.aborted) return
    if (error instanceof ApiError) throw error
    throw networkError(error, changes && !answered)
  }
}
