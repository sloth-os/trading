// The part both mock model servers share: a loopback HTTP server that records every request, checks the key,
// and misbehaves on demand. Subclasses speak a protocol: they check a request, answer it and phrase errors.

import { createServer } from 'node:http'

const sleep = (ms) => new Promise((done) => setTimeout(done, ms))

/** Thrown while a request is checked: answered as an error of the protocol. */
export class Refused extends Error {
  constructor(status, kind, message, { param = null, headers = {} } = {}) {
    super(message)
    this.status = status
    this.kind = kind
    this.param = param
    this.headers = headers
  }
}

/** How a mock can misbehave; see `MockModelServer.misbehave`. */
const MODES = ['unauthorized', 'rate-limit', 'cut-stream', 'refusal', 'slow-first-byte']

export class MockModelServer {
  /** `keys`: the accepted API keys. `models`: the ids it lists and serves. `known`: see `fillSchema`. */
  constructor({ keys, models, known = {} }) {
    this.keys = keys
    this.models = models
    this.known = known
    /** Every request in order: `{ at, method, path, query, headers, body, status, closedEarly }`. */
    this.requests = []
    /** Names of request parameters that are answered with a 400 naming the parameter. */
    this.rejected = new Set()
    /** Pause before every streamed event after the first. */
    this.eventDelayMs = 0
    this.faults = []
    this.server = createServer((request, response) => void this.serve(request, response))
    // A forgotten mock must not keep the process alive.
    this.server.unref()
  }

  async listen(port = 0) {
    await new Promise((done, fail) => {
      this.server.once('error', fail)
      this.server.listen(port, '127.0.0.1', done)
    })
    return this
  }

  get port() {
    return this.server.address().port
  }

  async close() {
    this.server.closeAllConnections()
    await new Promise((done) => this.server.close(done))
  }

  /**
   * Answer the next `times` model requests with a fault:
   * `unauthorized` (401), `rate-limit` (429 with `retry-after: retryAfter` seconds), `cut-stream` (the
   * connection breaks in the middle of the text), `refusal` (the model declines) or `slow-first-byte`
   * (nothing for `delayMs`).
   */
  misbehave(mode, { times = 1, retryAfter = 1, delayMs = 1_000 } = {}) {
    if (!MODES.includes(mode)) throw new Error(`unknown mode ${mode}: expected one of ${MODES.join(', ')}`)
    this.faults.push(...Array.from({ length: times }, () => ({ mode, retryAfter, delayMs })))
  }

  /** The recorded model requests (not the model listings) from index `from` on. */
  calls(from = 0) {
    return this.requests.filter((request) => request.method === 'POST').slice(from)
  }

  async serve(request, response) {
    const url = new URL(request.url, 'http://mock')
    const record = { at: Date.now(), method: request.method, path: url.pathname, query: Object.fromEntries(url.searchParams), headers: request.headers, body: null, status: 0, closedEarly: false }
    this.requests.push(record)
    response.on('close', () => (record.closedEarly = !response.writableFinished))
    try {
      const chunks = []
      for await (const chunk of request) chunks.push(chunk)
      if (chunks.length > 0) {
        try {
          record.body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
        } catch {
          throw new Refused(400, 'invalid', 'The request body is not valid JSON.')
        }
      }
      await this.answer(record, response)
    } catch (error) {
      const refused = error instanceof Refused ? error : new Refused(500, 'server', `mock failure: ${error.message}`)
      if (response.headersSent) response.destroy()
      else this.json(record, response, refused.status, this.errorBody(refused), refused.headers)
    }
  }

  async answer(record, response) {
    if (!this.keys.includes(this.keyOf(record.headers))) throw new Refused(401, 'auth', 'The API key is not valid.')
    if (record.method === 'GET' && record.path === '/v1/models') return this.json(record, response, 200, this.modelList())
    if (record.method !== 'POST' || record.path !== this.completionPath) throw new Refused(404, 'not_found', `There is no ${record.method} ${record.path}.`)
    const fault = this.faults.shift() ?? { mode: null }
    if (fault.mode === 'unauthorized') throw new Refused(401, 'auth', 'The API key is not valid.')
    if (fault.mode === 'rate-limit') throw new Refused(429, 'rate_limit', 'Too many requests.', { headers: { 'retry-after': String(fault.retryAfter) } })
    const body = record.body ?? {}
    if (!this.models.includes(body.model)) throw new Refused(404, 'model', `The model ${JSON.stringify(body.model)} does not exist.`)
    for (const name of this.rejected) if (name in body) throw this.unsupportedParameter(name)
    this.checkRequest(body)
    if (fault.mode === 'slow-first-byte') await sleep(fault.delayMs)
    if (response.destroyed) return
    await this.complete(record, response, { declined: fault.mode === 'refusal', cut: fault.mode === 'cut-stream' })
  }

  json(record, response, status, body, headers = {}) {
    record.status = status
    response.writeHead(status, { 'content-type': 'application/json', ...headers })
    response.end(JSON.stringify(body))
  }

  /**
   * Send server-sent events, one per write. `events` are the lines of an event without the blank line; with
   * `cutAfter` the connection breaks after that many events.
   */
  async stream(record, response, events, cutAfter = Infinity) {
    record.status = 200
    response.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' })
    for (const [index, event] of events.entries()) {
      if (response.destroyed) return
      if (index >= cutAfter) {
        // Let what was written reach the client before the connection breaks.
        await sleep(50)
        response.destroy()
        return
      }
      if (index > 0 && this.eventDelayMs > 0) await sleep(this.eventDelayMs)
      response.write(`${event}\n\n`)
    }
    response.end()
  }
}
