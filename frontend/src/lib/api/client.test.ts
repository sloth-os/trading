import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api, http, setCsrfToken, setUnauthorizedHandler, unwrap } from './client'
import { ApiError, errorFromBody, normalizeFieldErrors, parseRetryAfter } from './errors'

function json(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), { status: 200, ...init, headers: { 'Content-Type': 'application/json', ...init.headers } })
}

describe('ApiError mapping', () => {
  it('reads the error envelope', () => {
    const error = errorFromBody(422, { error: { code: 'insufficient_buying_power', message: 'Order needs 12,480.00 USD.', details: { required: '12480.00', available: '9912.33' } } })
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 422, code: 'insufficient_buying_power', message: 'Order needs 12,480.00 USD.', details: { required: '12480.00', available: '9912.33' } })
    expect(error.isValidation).toBe(true)
  })

  it('exposes field errors by field name without the body prefix', () => {
    const error = errorFromBody(422, {
      error: { code: 'validation_failed', message: 'Some values are not valid.', details: { fields: [{ field: 'body.username', message: 'must be 3 to 32 characters', type: 'value_error' }, { field: 'body.settings.theme', message: 'unknown theme' }] } },
    })
    expect(error.fieldErrors).toEqual({ username: 'must be 3 to 32 characters', 'settings.theme': 'unknown theme' })
    expect(normalizeFieldErrors({ email: ['already used'] })).toEqual({ email: 'already used' })
  })

  it('falls back to a code and message per status when the body is not an envelope', () => {
    expect(errorFromBody(409, null)).toMatchObject({ code: 'conflict', status: 409 })
    expect(errorFromBody(500, '<html>')).toMatchObject({ code: 'server_error' })
    expect(errorFromBody(429, {}, '7')).toMatchObject({ code: 'rate_limited', retryAfter: 7, isRateLimited: true })
  })

  it('takes a 404 for the word of the server only when the server has said it', () => {
    expect(errorFromBody(404, { error: { code: 'not_found', message: 'Strategy not found.' } }).isNotFound).toBe(true)
    expect(errorFromBody(404, { detail: 'Not Found' }).isNotFound).toBe(true)
    // `404 page not found` of a proxy that knows no way to the server yet: nothing was deleted, and nothing was done.
    const lost = errorFromBody(404, null, null, true)
    expect([lost.isNotFound, lost.isNetwork, lost.maybeDone]).toEqual([false, true, false])
  })

  it('parses Retry-After as seconds or as a date', () => {
    expect(parseRetryAfter('12')).toBe(12)
    expect(parseRetryAfter('Wed, 21 Oct 2026 07:28:30 GMT', Date.parse('2026-10-21T07:28:00Z'))).toBe(30)
    expect(parseRetryAfter('soon')).toBeNull()
  })
})

describe('api client', () => {
  const fetchMock = vi.fn<typeof fetch>()
  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
    setCsrfToken('csrf-123')
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    setCsrfToken(null)
    setUnauthorizedHandler(null)
  })
  const sent = (index = 0) => fetchMock.mock.calls[index]?.[0] as Request

  it('sends cookies and the CSRF header on unsafe methods only', async () => {
    fetchMock.mockImplementation(async () => json({ items: [], next_cursor: null }))
    await unwrap(api.GET('/api/v1/notifications', { params: { query: { limit: 5 } } }))
    expect(sent(0).method).toBe('GET')
    expect(new URL(sent(0).url).pathname + new URL(sent(0).url).search).toBe('/api/v1/notifications?limit=5')
    expect(sent(0).headers.has('X-CSRF-Token')).toBe(false)
    expect(sent(0).credentials).toBe('same-origin')

    fetchMock.mockImplementation(async () => json({ updated: 1, unread: 0 }))
    await unwrap(api.POST('/api/v1/notifications/read', { body: { ids: [3] } }))
    expect(sent(1).method).toBe('POST')
    expect(sent(1).headers.get('X-CSRF-Token')).toBe('csrf-123')
    expect(await sent(1).json()).toEqual({ ids: [3] })

    fetchMock.mockImplementation(async () => new Response(null, { status: 204 }))
    await http.delete('/auth/tokens/4')
    expect(sent(2).method).toBe('DELETE')
    expect(new URL(sent(2).url).pathname).toBe('/api/v1/auth/tokens/4')
    expect(sent(2).headers.get('X-CSRF-Token')).toBe('csrf-123')

    await http.patch('/auth/me', { display_name: 'A' })
    expect(sent(3).headers.get('X-CSRF-Token')).toBe('csrf-123')
  })

  it('sends no CSRF header before the session is known', async () => {
    setCsrfToken(null)
    fetchMock.mockImplementation(async () => json({}))
    await http.post('/auth/login', { username: 'a', password: 'b' })
    expect(sent().headers.has('X-CSRF-Token')).toBe(false)
  })

  it('throws a typed ApiError for a failed request', async () => {
    fetchMock.mockImplementation(async () => json({ error: { code: 'world_busy', message: 'The world is running.' } }, { status: 409 }))
    await expect(unwrap(api.GET('/api/v1/meta'))).rejects.toMatchObject({ name: 'ApiError', status: 409, code: 'world_busy', message: 'The world is running.' })
  })

  it('maps a transport failure to network_error', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))
    await expect(http.get('/meta')).rejects.toMatchObject({ status: 0, code: 'network_error', isNetwork: true })
  })

  it.each<[string, () => Promise<unknown>, () => Promise<Response>, boolean]>([
    ['a change that got no answer', () => http.patch('/deployments/3', { status: 'paused' }), () => Promise.reject(new TypeError('Failed to fetch')), true],
    ['a change on which a proxy gave up', () => http.post('/deployments', {}), async () => new Response('<h1>504</h1>', { status: 504 }), true],
    ['a question that got no answer', () => http.get('/deployments'), () => Promise.reject(new TypeError('Failed to fetch')), false],
    ['a question on which a proxy gave up', () => http.get('/deployments'), async () => new Response('<h1>504</h1>', { status: 504 }), false],
    ['a change that failed on the server, which says so', () => http.post('/deployments', {}), async () => json({ error: { code: 'internal_error', message: 'The server ran into a problem.' } }, { status: 500 }), false],
    ['a change that was refused', () => http.delete('/deployments/3'), async () => new Response('', { status: 403 }), false],
  ])('knows what may have been carried out all the same: %s', async (_, request, answer, maybeDone) => {
    fetchMock.mockImplementation(answer)
    await expect(request()).rejects.toMatchObject({ maybeDone })
  })

  it.each(['/accounts/3/orders/preview', '/market/screen', '/market/indicators', '/quant/validate', '/optimizations/plan', '/agents/4/trials/plan', '/competitions/find', '/providers/probe', '/providers/5/test', '/providers/5/capabilities', '/admin/providers/5/test'])(
    'knows a question that carries a document: %s',
    async (path) => {
      fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))
      await expect(http.post(path, {})).rejects.toMatchObject({ maybeDone: false, message: 'Could not reach the server. Check your connection and try again.' })
    },
  )

  it.each([
    ['POST', true],
    ['GET', false],
  ])('takes an answer that breaks off, or a page of somebody else on the way, for none (%s)', async (method, maybeDone) => {
    const cut = new ReadableStream<Uint8Array>({
      start: (controller) => controller.enqueue(new TextEncoder().encode('{"id": 1')),
      pull: (controller) => controller.error(new TypeError('network error')),
    })
    const replies = [
      new Response(cut, { status: 201, headers: { 'Content-Type': 'application/json' } }),
      new Response('<html>Sign in to this network</html>', { headers: { 'Content-Type': 'text/html; charset=utf-8' } }),
    ]
    for (const reply of replies) {
      fetchMock.mockResolvedValueOnce(reply)
      const answer = method === 'POST' ? api.POST('/api/v1/watchlists', { body: { name: 'Tech' } }) : http.get('/watchlists')
      await expect(answer).rejects.toMatchObject({ name: 'ApiError', code: 'network_error', maybeDone })
    }
  })

  it('signs out on 401, except for wrong credentials', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    fetchMock.mockImplementation(async () => json({ error: { code: 'invalid_credentials', message: 'The user name or password is not correct.' } }, { status: 401 }))
    await expect(http.post('/auth/login', {})).rejects.toMatchObject({ code: 'invalid_credentials' })
    expect(onUnauthorized).not.toHaveBeenCalled()

    fetchMock.mockImplementation(async () => json({ error: { code: 'session_expired', message: 'The session has expired. Sign in again.' } }, { status: 401 }))
    await expect(http.get('/jobs')).rejects.toMatchObject({ status: 401, code: 'session_expired' })
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
    expect(onUnauthorized.mock.calls[0]?.[0]).toBeInstanceOf(ApiError)
  })
})
