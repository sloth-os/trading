/** Typed errors for everything that can go wrong talking to the API. */

export interface ApiErrorInit {
  status: number
  code: string
  message: string
  details?: Record<string, unknown>
  /** Seconds to wait before retrying (from `Retry-After`). */
  retryAfter?: number | null
  /** See `ApiError.maybeDone`. */
  maybeDone?: boolean
}

/**
 * An error answered by the API (`{"error": {"code", "message", "details"}}`), or a transport failure
 * (`status` 0, code `network_error`). `code` is stable and safe to branch on; `message` is for people.
 */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown>
  readonly retryAfter: number | null
  /** The request was to change something and got no answer: nobody knows whether it was carried out. */
  readonly maybeDone: boolean

  constructor(init: ApiErrorInit) {
    super(init.message)
    this.name = 'ApiError'
    this.status = init.status
    this.code = init.code
    this.details = init.details ?? {}
    this.retryAfter = init.retryAfter ?? null
    this.maybeDone = init.maybeDone ?? false
  }

  /** Field-level validation messages from `details.fields`, keyed by field name (dotted for nested fields). */
  get fieldErrors(): Record<string, string> {
    return normalizeFieldErrors(this.details.fields)
  }

  /** What the server says about single fields, for people (`Symbols 2: …`), without what `message` says already. */
  get fieldReasons(): string[] {
    return Object.entries(this.fieldErrors)
      .filter(([, reason]) => !this.message.includes(reason))
      .map(([field, reason]) => (field === '_' ? reason : `${fieldLabel(field)}: ${reason.replace(/^String should match pattern .*/s, 'has characters that are not allowed here, or is too long')}`))
  }

  get isNetwork(): boolean {
    return this.status === 0
  }
  get isUnauthenticated(): boolean {
    return this.status === 401
  }
  get isNotFound(): boolean {
    return this.status === 404
  }
  get isValidation(): boolean {
    return this.status === 422
  }
  get isRateLimited(): boolean {
    return this.status === 429
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError
}

/** The server says that what the request was about does not exist, or not any more. It does not come back. */
export function isGone(error: unknown): boolean {
  return isApiError(error) && error.isNotFound
}

/** The server has not decided on the request: no answer at all, or a failure on its way. A change may have been made all the same. */
export function isUnanswered(error: unknown): boolean {
  return !isApiError(error) || error.isNetwork || error.status >= 500
}

/** What to say instead of "could not", when nobody knows whether it was carried out. */
export const NO_ANSWER = {
  title: 'No answer from the server',
  message: 'The action may have been carried out all the same. Look at the page before you repeat it.',
} as const
const unsure = `${NO_ANSWER.title}. ${NO_ANSWER.message}`

export const UNREACHABLE = 'Could not reach the server. Check your connection and try again.'

const STATUS_FALLBACK: Record<number, [code: string, message: string]> = {
  400: ['bad_request', 'The request could not be understood.'],
  401: ['not_authenticated', 'You are not signed in.'],
  403: ['forbidden', 'You are not allowed to do that.'],
  404: ['not_found', 'That could not be found.'],
  409: ['conflict', 'That conflicts with the current state.'],
  413: ['too_large', 'The request is too large.'],
  422: ['validation_failed', 'Some values are not valid.'],
  429: ['rate_limited', 'Too many requests. Wait a moment and try again.'],
  502: ['upstream_error', 'An upstream service failed.'],
  503: ['service_unavailable', 'The service is temporarily unavailable.'],
  504: ['gateway_timeout', 'The server took too long to answer.'],
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** `Retry-After` as seconds: accepts delta-seconds or an HTTP date. */
export function parseRetryAfter(value: string | null | undefined, now: number = Date.now()): number | null {
  if (!value) return null
  const trimmed = value.trim()
  if (/^\d+(\.\d+)?$/.test(trimmed)) return Math.max(0, Math.ceil(Number(trimmed)))
  const date = Date.parse(trimmed)
  if (Number.isNaN(date)) return null
  return Math.max(0, Math.ceil((date - now) / 1000))
}

/** Build an ApiError from a parsed response body, whatever shape it has. `changes`: the request was to change something. */
export function errorFromBody(status: number, body: unknown, retryAfterHeader?: string | null, changes = false): ApiError {
  const retryAfter = parseRetryAfter(retryAfterHeader)
  const fallback = STATUS_FALLBACK[status] ?? [
    status >= 500 ? 'server_error' : 'request_failed',
    status >= 500 ? 'The server ran into a problem.' : 'The request failed.',
  ]
  const inner = isRecord(body) && isRecord(body.error) ? body.error : null
  if (inner) {
    const code = typeof inner.code === 'string' && inner.code ? inner.code : fallback[0]
    const message = typeof inner.message === 'string' && inner.message ? inner.message : fallback[1]
    const details = isRecord(inner.details) ? inner.details : {}
    return new ApiError({ status, code, message, details, retryAfter })
  }
  // FastAPI's own validation shape, in case a route answers before the envelope handler runs.
  if (isRecord(body) && Array.isArray(body.detail)) {
    return new ApiError({ status, code: fallback[0], message: fallback[1], details: { fields: body.detail }, retryAfter })
  }
  if (isRecord(body) && typeof body.detail === 'string') {
    return new ApiError({ status, code: fallback[0], message: body.detail, retryAfter })
  }
  // Not the platform's own words, but those of a proxy in front of the server. One that knows no way to it, because the server
  // is just starting for example, answers 404: that says nothing about what was asked for, and nobody has received it.
  if (status === 404) return networkError()
  // Or it has waited in vain.
  const maybeDone = changes && status >= 500
  return new ApiError({ status, code: fallback[0], message: maybeDone ? unsure : fallback[1], retryAfter, maybeDone })
}

/** Read a failed `Response` into an ApiError. Never throws. */
export async function errorFromResponse(response: Response, changes = false): Promise<ApiError> {
  let body: unknown = null
  try {
    const text = await response.text()
    if (text) body = JSON.parse(text)
  } catch {
    body = null
  }
  return errorFromBody(response.status, body, response.headers.get('Retry-After'), changes)
}

export function networkError(cause?: unknown, changes = false): ApiError {
  const error = new ApiError({
    status: 0,
    code: 'network_error',
    message: changes ? unsure : UNREACHABLE,
    maybeDone: changes,
  })
  if (cause !== undefined) (error as { cause?: unknown }).cause = cause
  return error
}

/**
 * Normalize `details.fields` to `{field: message}`. Accepts a mapping (`{"username": "taken"}`, values may be
 * strings or string lists) and a list of items with `loc`/`path`/`field` and `msg`/`message`.
 */
export function normalizeFieldErrors(fields: unknown): Record<string, string> {
  const out: Record<string, string> = {}
  if (Array.isArray(fields)) {
    for (const item of fields) {
      if (!isRecord(item)) continue
      const rawPath = item.field ?? item.path ?? item.loc
      const parts = Array.isArray(rawPath) ? rawPath.map(String) : typeof rawPath === 'string' ? rawPath.split('.') : []
      const path = parts.filter((part, index) => !(index === 0 && (part === 'body' || part === 'query' || part === '$')))
      const message = item.message ?? item.msg
      const key = path.join('.') || '_'
      if (typeof message === 'string' && !(key in out)) out[key] = message
    }
  } else if (isRecord(fields)) {
    for (const [key, value] of Object.entries(fields)) {
      if (typeof value === 'string') out[key] = value
      else if (Array.isArray(value) && typeof value[0] === 'string') out[key] = value[0]
      else if (isRecord(value) && typeof value.message === 'string') out[key] = value.message
    }
  }
  return out
}

/** `config.symbols.1` → `Symbols 2`: the words of the form, without the envelopes of the request, counted from one. */
function fieldLabel(field: string): string {
  const words = field
    .replace(/^config\.(?:backtest\.)?/, '')
    .replace(/\.(\d+)(?=\.|$)/g, (_, index: string) => ` ${Number(index) + 1}`)
    .replace(/[._]/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/**
 * A short sentence for any thrown value, for toasts and inline errors. `unsure` says what may have happened and where to
 * look, for a change without an answer whose outcome is not to be seen on the page.
 */
export function errorMessage(error: unknown, fallback = 'Something went wrong.', unsure?: string): string {
  if (error instanceof ApiError) return error.maybeDone && unsure ? `${NO_ANSWER.title}. ${unsure}` : error.message
  if (error instanceof Error && error.message) return error.message
  return fallback
}
