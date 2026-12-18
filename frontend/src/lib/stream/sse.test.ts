import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '../api/errors'
import { postStream, readSse } from './postStream'
import { createSseParser, parseSse, type SseMessage } from './sse'

function collect(chunks: string[]): { messages: SseMessage[]; comments: string[] } {
  const messages: SseMessage[] = []
  const comments: string[] = []
  const parser = createSseParser(
    (message) => messages.push(message),
    (comment) => comments.push(comment),
  )
  for (const chunk of chunks) parser.feed(chunk)
  return { messages, comments }
}

function streamOf(chunks: (string | Uint8Array)[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk)
      controller.close()
    },
  })
}

describe('event-stream parser', () => {
  const document = 'event: text.delta\ndata: {"text":"Hel"}\n\n: ping\n\nevent: text.delta\ndata: {"text":"lo"}\n\ndata: plain\n\n'

  it('parses events, default event name and comments', () => {
    const { messages, comments } = collect([document])
    expect(messages).toEqual([
      { event: 'text.delta', data: '{"text":"Hel"}' },
      { event: 'text.delta', data: '{"text":"lo"}' },
      { event: 'message', data: 'plain' },
    ])
    expect(comments).toEqual(['ping'])
  })

  it('gives the same result for every chunk boundary', () => {
    const whole = collect([document]).messages
    for (let cut = 1; cut < document.length; cut += 1) {
      expect(collect([document.slice(0, cut), document.slice(cut)]).messages).toEqual(whole)
    }
    expect(collect([...document]).messages).toEqual(whole)
  })

  it('joins several data lines with a newline', () => {
    expect(parseSse('data: line one\ndata: line two\ndata:\ndata: line four\n\n')).toEqual([{ event: 'message', data: 'line one\nline two\n\nline four' }])
  })

  it('accepts CRLF and CR line endings, also split between chunks', () => {
    expect(collect(['event: a\r', '\ndata: 1\r\n\r', '\ndata: 2\r\r']).messages).toEqual([
      { event: 'a', data: '1' },
      { event: 'message', data: '2' },
    ])
  })

  it('ignores events without data, unknown fields and an unterminated tail', () => {
    expect(parseSse('event: empty\n\nfoo: bar\ndata: x\nid: 7\nretry: 1500\n\ndata: unfinished')).toEqual([{ event: 'message', data: 'x', id: '7', retry: 1500 }])
  })

  it('keeps only one leading space of a value and strips a byte-order mark', () => {
    expect(parseSse('\uFEFFdata:  two spaces\n\ndata:none\n\n')).toEqual([
      { event: 'message', data: ' two spaces' },
      { event: 'message', data: 'none' },
    ])
  })
})

describe('readSse', () => {
  it('decodes multi-byte characters split across chunks', async () => {
    const bytes = new TextEncoder().encode('data: caf\u00e9 \u{1F9A5}\n\n')
    const middle = bytes.length - 5
    const messages: SseMessage[] = []
    for await (const message of readSse(streamOf([bytes.slice(0, middle), bytes.slice(middle)]))) messages.push(message)
    expect(messages).toEqual([{ event: 'message', data: 'caf\u00e9 \u{1F9A5}' }])
  })
})

describe('postStream', () => {
  const respond = (body: ReadableStream<Uint8Array> | string, init: ResponseInit = {}) =>
    vi.fn<typeof fetch>(async () => new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' }, ...init }))

  it('yields typed events with parsed data', async () => {
    const fetchImpl = respond(streamOf(['event: message.start\ndata: {"message_id":1,"provider":"demo","model":"m"}\n\nevent: text.de', 'lta\ndata: {"text":"Hi"}\n\nevent: message.end\ndata: {"stop_reason":"end_turn"}\n\n']))
    const events = []
    for await (const event of postStream('/chat/threads/7/messages', { content: 'x' }, { fetchImpl })) events.push(event)
    expect(events.map((event) => event.event)).toEqual(['message.start', 'text.delta', 'message.end'])
    expect(events[1]).toEqual({ event: 'text.delta', data: { text: 'Hi' } })
    const [url, init] = fetchImpl.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/v1/chat/threads/7/messages')
    expect(init.method).toBe('POST')
    expect(new Headers(init.headers).get('Accept')).toBe('text/event-stream')
  })

  it('throws the error event as an ApiError', async () => {
    const fetchImpl = respond(streamOf(['event: text.delta\ndata: {"text":"a"}\n\nevent: error\ndata: {"code":"llm_upstream_error","message":"The model endpoint failed."}\n\n']))
    const seen: string[] = []
    const run = async () => {
      for await (const event of postStream('/ai/explain', {}, { fetchImpl })) seen.push(event.event)
    }
    await expect(run()).rejects.toMatchObject({ name: 'ApiError', code: 'llm_upstream_error', message: 'The model endpoint failed.' })
    expect(seen).toEqual(['text.delta'])
  })

  it('throws the error envelope of a failed request before any event', async () => {
    const fetchImpl = respond(JSON.stringify({ error: { code: 'no_llm_provider', message: 'Add a model provider first.' } }), { status: 409, headers: { 'Content-Type': 'application/json' } })
    const run = async () => {
      for await (const _ of postStream('/ai/strategy', {}, { fetchImpl })) void _
    }
    const error = await run().catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 409, code: 'no_llm_provider' })
  })

  it('ends quietly when aborted', async () => {
    const controller = new AbortController()
    let push!: (text: string) => void
    const body = new ReadableStream<Uint8Array>({
      start(streamController) {
        push = (text) => streamController.enqueue(new TextEncoder().encode(text))
      },
    })
    const fetchImpl = respond(body)
    const seen: string[] = []
    const done = (async () => {
      for await (const event of postStream('/ai/explain', {}, { fetchImpl, signal: controller.signal })) {
        seen.push(event.event)
        controller.abort()
        push('event: text.delta\ndata: {"text":"late"}\n\n')
      }
    })()
    push('event: status\ndata: {"stage":"calling_model"}\n\n')
    await done
    expect(seen).toEqual(['status'])
  })
})
