/**
 * The client order ids of submissions whose outcome is not known, per account and ticket content, for this browser
 * tab. An order that got no answer may have been placed, so submitting the same ticket again must carry the same
 * id: the server then returns the first order instead of placing a second one. The id is remembered before the order
 * is sent and forgotten once the server has decided on it, whatever happened to the page in the meantime.
 */
import { isApiError } from '@/lib/api'

import type { OrderRequest } from './types'

const PREFIX = 'sq:unanswered-order:'
/** Refusals given before the order is looked at. They say nothing about an earlier attempt that got no answer. */
const NOT_ABOUT_THE_ORDER = new Set([401, 403, 408, 429])
/** Fallback when storage is unavailable (blocked or full): lasts until the page is reloaded. */
const memory = new Map<string, string>()

function newClientOrderId(): string {
  const random = typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`
  return `web-${random}`
}

const keyOf = (accountId: number, request: OrderRequest) => `${PREFIX}${accountId}:${JSON.stringify(request)}`

/** The id for submitting this ticket: that of its unanswered submission, or a new one. */
export function rememberOrder(accountId: number, request: OrderRequest): string {
  const key = keyOf(accountId, request)
  try {
    const id = window.sessionStorage.getItem(key) ?? memory.get(key) ?? newClientOrderId()
    window.sessionStorage.setItem(key, id)
    return id
  } catch {
    const id = memory.get(key) ?? newClientOrderId()
    memory.set(key, id)
    return id
  }
}

export function forgetOrder(accountId: number, request: OrderRequest): void {
  const key = keyOf(accountId, request)
  memory.delete(key)
  try {
    window.sessionStorage.removeItem(key)
  } catch {
    // Storage is blocked: the id was kept in memory only.
  }
}

/** The request may have been carried out although no usable answer arrived (connection lost, server failure). */
export function isUnanswered(error: unknown): boolean {
  return !isApiError(error) || error.isNetwork || error.status >= 500
}

/** Whether the error is the server's decision on this order. A rejected order is stored with its id, so the next attempt is a new order. */
export function isDecision(error: unknown): boolean {
  return isApiError(error) && !isUnanswered(error) && !NOT_ABOUT_THE_ORDER.has(error.status)
}
