import { afterEach, expect, it, vi } from 'vitest'

import type { OrderRequest } from './types'
import { forgetOrder, rememberOrder } from './unanswered'

const request: OrderRequest = { symbol: 'AAPL', side: 'buy', type: 'market', tif: 'day', reduce_only: false, note: '', qty: '10' }

afterEach(() => vi.restoreAllMocks())

it('remembers one id per account and ticket until it is forgotten', () => {
  const id = rememberOrder(12, request)
  expect(id).toMatch(/^web-/)
  expect(rememberOrder(12, { ...request, qty: '3' })).not.toBe(id)
  expect(rememberOrder(13, request)).not.toBe(id)
  expect(rememberOrder(12, { ...request })).toBe(id)
  forgetOrder(12, request)
  expect(rememberOrder(12, request)).not.toBe(id)
})

it('survives a reload of the page in the same tab', async () => {
  const id = rememberOrder(12, request)
  vi.resetModules()
  const reloaded = await import('./unanswered')
  expect(reloaded.rememberOrder(12, request)).toBe(id)
})

it('works without storage while the page stays open', () => {
  const blocked = () => {
    throw new DOMException('denied', 'SecurityError')
  }
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked)
  vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(blocked)
  const id = rememberOrder(12, request)
  expect(rememberOrder(12, request)).toBe(id)
  forgetOrder(12, request)
  expect(rememberOrder(12, request)).not.toBe(id)
})
