import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { eventStream } from '@/lib/stream/eventStream'
import { TestProviders, createTestQueryClient } from '@/test/render'

import { makeQuote, mockApi } from '../trade/testing'
import { useBars, useQuote, useQuotes } from './api'

afterEach(() => vi.unstubAllGlobals())

function wrapper() {
  const queryClient = createTestQueryClient()
  return ({ children }: { children: ReactNode }) => <TestProviders queryClient={queryClient}>{children}</TestProviders>
}

describe('quotes', () => {
  it("does not show another world's price while the selected world's price loads", async () => {
    let answer = () => {}
    const loaded = new Promise<void>((resolve) => (answer = resolve))
    mockApi(async (call) => {
      if (call.path !== '/market/quotes') return undefined
      const world = Number(call.query.get('world_id'))
      if (world === 2) await loaded
      return { body: { world_id: world, quotes: [makeQuote({ price: world === 1 ? 250 : 40 })], missing: [] } }
    })
    const { result, rerender } = renderHook(({ world }) => useQuote('AAPL', world), { wrapper: wrapper(), initialProps: { world: 1 } })
    await waitFor(() => expect(result.current.quote?.price).toBe(250))
    // World 2 replays the past: the live price is not known there.
    rerender({ world: 2 })
    expect(result.current.quote).toBeNull()
    expect(result.current.isPending).toBe(true)
    await act(async () => answer())
    await waitFor(() => expect(result.current.quote?.price).toBe(40))
  })

  it('reports a symbol as loading, not as priceless, while its first quote is on the way', async () => {
    let answer = () => {}
    const loaded = new Promise<void>((resolve) => (answer = resolve))
    mockApi(async (call) => {
      if (call.path !== '/market/quotes') return undefined
      if (call.query.get('symbols') === 'MSFT') await loaded
      return { body: { world_id: 1, quotes: [makeQuote({ symbol: call.query.get('symbols') ?? '' })], missing: [] } }
    })
    const { result, rerender } = renderHook(({ symbol }) => useQuote(symbol, 1), { wrapper: wrapper(), initialProps: { symbol: 'AAPL' } })
    await waitFor(() => expect(result.current.quote?.symbol).toBe('AAPL'))
    rerender({ symbol: 'MSFT' })
    expect(result.current.quote).toBeNull()
    expect(result.current.isPending).toBe(true)
    await act(async () => answer())
    await waitFor(() => expect(result.current.quote?.symbol).toBe('MSFT'))
    expect(result.current.isPending).toBe(false)
  })

  it('asks for a long list in requests the server accepts', async () => {
    const symbols = Array.from({ length: 120 }, (_, index) => `SYM${String(index).padStart(3, '0')}`)
    const calls = mockApi((call) => {
      if (call.path !== '/market/quotes') return undefined
      const asked = (call.query.get('symbols') ?? '').split(',')
      return { body: { world_id: 1, quotes: asked.filter((symbol) => symbol !== 'SYM119').map((symbol) => makeQuote({ symbol })), missing: asked.filter((symbol) => symbol === 'SYM119') } }
    })
    const { result } = renderHook(() => useQuotes(symbols, 1), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(calls.map((call) => (call.query.get('symbols') ?? '').split(',').length)).toEqual([50, 50, 20])
    expect(result.current.bySymbol.size).toBe(119)
    expect(result.current.data?.missing).toEqual(['SYM119'])
  })

  it('keeps the newer price when an older quote event arrives late', async () => {
    mockApi((call) => (call.path === '/market/quotes' ? { body: { world_id: 1, quotes: [makeQuote({ price: 200, ts: '2026-03-02T15:00:30Z' })], missing: [] } } : undefined))
    const { result } = renderHook(() => useQuote('AAPL', 1), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.quote?.price).toBe(200))
    await act(async () => {
      eventStream.dispatch('quote', { symbol: 'AAPL', price: 190, change_pct: 0, ts: '2026-03-02T15:00:10Z', world_id: 1 })
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(result.current.quote?.price).toBe(200)
    act(() => eventStream.dispatch('quote', { symbol: 'AAPL', price: 201, change_pct: 0, ts: '2026-03-02T15:00:40Z', world_id: 1 }))
    await waitFor(() => expect(result.current.quote?.price).toBe(201))
  })

  it('takes both changes from the event: the first price of a new day has another previous close', async () => {
    mockApi((call) => (call.path === '/market/quotes' ? { body: { world_id: 1, quotes: [makeQuote({ price: 100, prev_close: 80, change: 20, change_pct: 0.25, ts: '2026-03-02T21:00:00Z' })], missing: [] } } : undefined))
    const { result } = renderHook(() => useQuote('AAPL', 1), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.quote?.price).toBe(100))
    act(() => eventStream.dispatch('quote', { symbol: 'AAPL', price: 105, change_pct: 0.05, ts: '2026-03-03T14:31:00Z', world_id: 1 }))
    await waitFor(() => expect(result.current.quote?.price).toBe(105))
    expect(result.current.quote?.change).toBeCloseTo(5, 10)
  })
})

it("does not draw one symbol's bars under the name of another", async () => {
  let answer = () => {}
  const loaded = new Promise<void>((resolve) => (answer = resolve))
  mockApi(async (call) => {
    if (call.path !== '/market/bars') return undefined
    const symbol = call.query.get('symbol')
    if (symbol === 'MSFT') await loaded
    return { body: { symbol, timeframe: '1d', bars: [{ t: 1_700_006_400, o: 1, h: 1, l: 1, c: symbol === 'MSFT' ? 2 : 1, v: 1 }] } }
  })
  const { result, rerender } = renderHook(({ symbol, limit }) => useBars(symbol, 1, limit), { wrapper: wrapper(), initialProps: { symbol: 'AAPL', limit: 100 } })
  await waitFor(() => expect(result.current.data?.bars[0]?.c).toBe(1))
  // Another range of the same symbol keeps the chart in place while it loads.
  rerender({ symbol: 'AAPL', limit: 200 })
  expect(result.current.data?.bars[0]?.c).toBe(1)
  rerender({ symbol: 'MSFT', limit: 200 })
  expect(result.current.data).toBeUndefined()
  await act(async () => answer())
  await waitFor(() => expect(result.current.data?.bars[0]?.c).toBe(2))
})
