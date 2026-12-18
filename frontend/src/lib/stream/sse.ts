/**
 * Incremental parser for `text/event-stream` (the WHATWG event-stream format).
 *
 * Feed it text chunks as they arrive; it calls `onEvent` once per complete event. Chunk boundaries may fall
 * anywhere — inside a line, between the CR and LF of a line ending, inside a multi-byte character (decode with
 * a streaming TextDecoder before feeding). Comment lines (starting with a colon) are ignored; several `data:`
 * lines are joined with a newline.
 */
export interface SseMessage {
  /** The `event:` field, `message` when absent. */
  event: string
  data: string
  id?: string
  retry?: number
}

export interface SseParser {
  feed(chunk: string): void
  /** Call when the stream ends: an unterminated final event is discarded, as the format requires. */
  reset(): void
}

export function createSseParser(onEvent: (message: SseMessage) => void, onComment?: (text: string) => void): SseParser {
  let buffer = ''
  let started = false
  let skipLf = false
  let eventName = ''
  let dataLines: string[] = []
  let lastId: string | undefined
  let retry: number | undefined

  function dispatch(): void {
    if (dataLines.length > 0) {
      const message: SseMessage = { event: eventName || 'message', data: dataLines.join('\n') }
      if (lastId !== undefined) message.id = lastId
      if (retry !== undefined) message.retry = retry
      onEvent(message)
    }
    eventName = ''
    dataLines = []
    retry = undefined
  }

  function handleLine(line: string): void {
    if (line === '') {
      dispatch()
      return
    }
    if (line.startsWith(':')) {
      onComment?.(line.slice(1).trimStart())
      return
    }
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    switch (field) {
      case 'event':
        eventName = value
        break
      case 'data':
        dataLines.push(value)
        break
      case 'id':
        if (!value.includes('\0')) lastId = value
        break
      case 'retry':
        if (/^\d+$/.test(value)) retry = Number(value)
        break
      default:
        break
    }
  }

  return {
    feed(chunk: string): void {
      if (!chunk) return
      let text = chunk
      if (!started) {
        started = true
        if (text.charCodeAt(0) === 0xfeff) text = text.slice(1)
      }
      if (skipLf) {
        skipLf = false
        if (text.startsWith('\n')) text = text.slice(1)
      }
      buffer += text
      let start = 0
      for (let i = 0; i < buffer.length; i += 1) {
        const ch = buffer.charCodeAt(i)
        if (ch !== 10 && ch !== 13) continue
        handleLine(buffer.slice(start, i))
        if (ch === 13) {
          if (i + 1 < buffer.length) {
            if (buffer.charCodeAt(i + 1) === 10) i += 1
          } else {
            // The LF of a CRLF pair may arrive in the next chunk.
            skipLf = true
          }
        }
        start = i + 1
      }
      buffer = buffer.slice(start)
    },
    reset(): void {
      buffer = ''
      skipLf = false
      eventName = ''
      dataLines = []
      retry = undefined
    },
  }
}

/** Parse a complete event-stream document (tests, small payloads). */
export function parseSse(text: string): SseMessage[] {
  const out: SseMessage[] = []
  createSseParser((message) => out.push(message)).feed(text)
  return out
}
