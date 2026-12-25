/**
 * The API client. One fetch core (`apiFetch`) carries the rules of the HTTP API for every request:
 * cookies are sent, unsafe methods carry `X-CSRF-Token`, failures become `ApiError`, and a `401` that means
 * "your session is gone" makes the session provider ask whether it is. The typed `api` client (openapi-fetch) and the untyped `http`
 * helpers both go through it.
 */
import createClient from 'openapi-fetch'

import { ApiError, errorFromResponse, networkError } from './errors'
import type { paths } from './schema'

/** Prefix of every route. The typed client's paths carry it (`api.GET('/api/v1/auth/me')`); `http` adds it. */
export const API_BASE = '/api/v1'

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])
/** Questions that carry a document and are therefore asked by POST. They change nothing either. */
const QUESTIONS = /\/(orders\/preview|(optimizations|trials)\/plan|market\/(indicators|screen)|quant\/validate|competitions\/find|providers\/(probe|\d+\/(test|capabilities)))$/
/** 401 codes that describe the request (wrong password), not the session. */
const CREDENTIAL_CODES = new Set(['invalid_credentials'])
const STALE_SESSION_CODES = new Set(['csrf_failed', 'password_change_required'])

type UnauthorizedHandler = (error: ApiError) => void

let csrfToken: string | null = null
let unauthorizedHandler: UnauthorizedHandler | null = null
let staleTokenHandler: (() => void) | null = null

/** Set by the session provider from `GET /auth/me`; cleared on sign-out. Kept in memory only. */
export function setCsrfToken(token: string | null): void {
  csrfToken = token
}
export function getCsrfToken(): string | null {
  return csrfToken
}
/** Called when the server says the session is no longer valid. Returns a function that removes the handler. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): () => void {
  unauthorizedHandler = handler
  return () => {
    if (unauthorizedHandler === handler) unauthorizedHandler = null
  }
}

/**
 * Called when a request was refused because its CSRF token is not the session's or because the user has to
 * change a temporary password first: another tab of this browser signed in, so the token (and possibly the user)
 * known here is out of date. Returns the removal function.
 */
export function setStaleTokenHandler(handler: (() => void) | null): () => void {
  staleTokenHandler = handler
  return () => {
    if (staleTokenHandler === handler) staleTokenHandler = null
  }
}

function withCsrf(request: Request): Request {
  if (csrfToken && !SAFE_METHODS.has(request.method.toUpperCase()) && !request.headers.has('X-CSRF-Token')) {
    request.headers.set('X-CSRF-Token', csrfToken)
  }
  return request
}

/** Headers for a hand-built request (the streaming helper uses this). */
export function apiHeaders(method: string, extra?: HeadersInit): Headers {
  const headers = new Headers(extra)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  if (csrfToken && !SAFE_METHODS.has(method.toUpperCase())) headers.set('X-CSRF-Token', csrfToken)
  return headers
}

/** Turn a failed response into a thrown ApiError and apply the session rules. */
export async function failFromResponse(response: Response, changes = false): Promise<never> {
  const error = await errorFromResponse(response, changes)
  if (error.status === 401 && !CREDENTIAL_CODES.has(error.code)) unauthorizedHandler?.(error)
  if (error.status === 403 && STALE_SESSION_CODES.has(error.code)) staleTokenHandler?.()
  throw error
}

/** The fetch core. Resolves with a successful response or throws an ApiError. */
export async function apiFetch(request: Request): Promise<Response> {
  const changes = !SAFE_METHODS.has(request.method.toUpperCase()) && !QUESTIONS.test(new URL(request.url).pathname)
  let response: Response
  try {
    response = await fetch(withCsrf(request))
    // The answer is there when all of it is: one that breaks off, or a page of somebody else on the way, tells nothing.
    if (response.ok) await response.clone().arrayBuffer()
    if (response.ok && response.headers.get('Content-Type')?.startsWith('text/html')) throw new TypeError('Not an answer of the API')
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === 'AbortError') throw cause
    throw networkError(cause, changes)
  }
  if (!response.ok) return failFromResponse(response, changes)
  return response
}

/** Typed client for the routes described in `schema.d.ts`. Errors are thrown, so `data` is set on return. */
export const api = createClient<paths>({
  baseUrl: typeof window === 'undefined' ? 'http://localhost' : window.location.origin,
  credentials: 'same-origin',
  headers: { Accept: 'application/json' },
  fetch: apiFetch,
})

/** Unwrap an openapi-fetch result: `const me = await unwrap(api.GET('/api/v1/auth/me'))`. */
export async function unwrap<T>(call: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data } = await call
  return data as T
}

export type QueryParams = Record<string, string | number | boolean | null | undefined | readonly (string | number)[]>

export interface HttpOptions {
  query?: QueryParams
  body?: unknown
  signal?: AbortSignal
  headers?: HeadersInit
}

export function buildUrl(path: string, query?: QueryParams): string {
  const url = path.startsWith('/api/') ? path : `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`
  if (!query) return url
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined || value === '') continue
    if (Array.isArray(value)) search.set(key, value.join(','))
    else search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `${url}?${text}` : url
}

async function send<T>(method: string, path: string, options: HttpOptions = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  let body: BodyInit | undefined
  if (options.body !== undefined) {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(options.body)
  }
  const request = new Request(new URL(buildUrl(path, options.query), window.location.origin), {
    method,
    headers,
    body,
    credentials: 'same-origin',
    signal: options.signal,
  })
  const response = await apiFetch(request)
  if (response.status === 204 || response.headers.get('Content-Length') === '0') return undefined as T
  const text = await response.text()
  return (text ? JSON.parse(text) : undefined) as T
}

/**
 * Untyped helpers for routes that are not in `schema.d.ts` yet. Paths are relative to `/api/v1`.
 * `const page = await http.get<Page<Order>>('/accounts/12/orders', { query: { status: 'open' } })`
 */
export const http = {
  get: <T>(path: string, options?: Omit<HttpOptions, 'body'>) => send<T>('GET', path, options),
  post: <T>(path: string, body?: unknown, options?: Omit<HttpOptions, 'body'>) => send<T>('POST', path, { ...options, body }),
  put: <T>(path: string, body?: unknown, options?: Omit<HttpOptions, 'body'>) => send<T>('PUT', path, { ...options, body }),
  patch: <T>(path: string, body?: unknown, options?: Omit<HttpOptions, 'body'>) => send<T>('PATCH', path, { ...options, body }),
  delete: <T = void>(path: string, options?: HttpOptions) => send<T>('DELETE', path, options),
}
