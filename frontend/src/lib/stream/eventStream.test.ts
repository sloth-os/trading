import { QueryClient } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { EventStreamClient, INVALIDATION_INTERVAL_MS } from './eventStream'

class FakeSource {
  static instances: FakeSource[] = []
  readyState = 0
  onopen: ((event: Event) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  closed = false
  private listeners = new Map<string, ((event: MessageEvent) => void)[]>()
  constructor(readonly url: string) {
    FakeSource.instances.push(this)
  }
  addEventListener(type: string, listener: (event: MessageEvent) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener])
  }
  close(): void {
    this.closed = true
  }
  open(): void {
    this.onopen?.(new Event('open'))
  }
  fail(): void {
    this.onerror?.(new Event('error'))
  }
  emit(type: string, data: string): void {
    for (const listener of this.listeners.get(type) ?? []) listener({ data } as MessageEvent)
  }
}

function setup() {
  FakeSource.instances = []
  const queryClient = new QueryClient()
  const stream = new EventStreamClient({ createSource: (url) => new FakeSource(url), baseDelay: 1000, maxDelay: 8000, random: () => 1 })
  return { stream, queryClient, last: () => FakeSource.instances[FakeSource.instances.length - 1] as FakeSource }
}

describe('event stream', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('opens one source and dispatches typed events to subscribers', () => {
    const { stream, queryClient, last } = setup()
    const orders = vi.fn()
    const everything = vi.fn()
    stream.subscribe('order', orders)
    stream.subscribeAll(everything)
    stream.start(queryClient)
    stream.start(queryClient)
    expect(FakeSource.instances).toHaveLength(1)
    expect(last().url).toBe('/api/v1/stream')
    last().open()
    expect(stream.status).toBe('open')

    last().emit('order', '{"account_id":12,"order_id":345,"status":"filled","symbol":"AAPL"}')
    last().emit('job', '{"job_id":1,"kind":"backtest","status":"running","progress":0.5,"ref_type":"backtest","ref_id":9}')
    expect(orders).toHaveBeenCalledTimes(1)
    expect(orders).toHaveBeenCalledWith({ account_id: 12, order_id: 345, status: 'filled', symbol: 'AAPL' })
    expect(everything.mock.calls.map((call) => call[0])).toEqual(['order', 'job'])
  })

  it('stops delivering after unsubscribe and survives a failing subscriber and bad JSON', () => {
    const { stream, queryClient, last } = setup()
    const errorLog = vi.spyOn(console, 'error').mockImplementation(() => {})
    const good = vi.fn()
    stream.subscribe('account', () => {
      throw new Error('boom')
    })
    const off = stream.subscribe('account', good)
    stream.start(queryClient)
    last().open()
    last().emit('account', 'not json')
    last().emit('account', '{"account_id":1}')
    expect(good).toHaveBeenCalledTimes(1)
    expect(errorLog).toHaveBeenCalled()
    off()
    last().emit('account', '{"account_id":1}')
    expect(good).toHaveBeenCalledTimes(1)
  })

  it('invalidates the query keys registered for an event', () => {
    const { stream, queryClient, last } = setup()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    stream.invalidateOn('order', (event) => [['orders'], ['accounts', 'detail', event.account_id]])
    stream.invalidateOn('quote', () => undefined)
    stream.start(queryClient)
    last().open()
    last().emit('order', '{"account_id":12,"order_id":1,"status":"new","symbol":"MSFT"}')
    last().emit('quote', '{"symbol":"MSFT","price":1,"change_pct":0,"ts":"2026-01-02T15:00:00Z","world_id":1}')
    expect(invalidate.mock.calls.map((call) => call[0])).toEqual([{ queryKey: ['orders'] }, { queryKey: ['accounts', 'detail', 12] }])
  })

  it('refetches at once on the first event, and once more for all that follow closely', () => {
    const { stream, queryClient, last } = setup()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    stream.invalidateOn('account', () => [['accounts']])
    stream.start(queryClient)
    last().open()
    const emit = () => last().emit('account', '{"account_id":12}')
    for (let session = 0; session < 20; session += 1) emit()
    expect(invalidate).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(INVALIDATION_INTERVAL_MS)
    expect(invalidate).toHaveBeenCalledTimes(2)
    // Nothing came in the meantime: no further request, and the next event is answered at once again.
    vi.advanceTimersByTime(INVALIDATION_INTERVAL_MS * 3)
    expect(invalidate).toHaveBeenCalledTimes(2)
    emit()
    expect(invalidate).toHaveBeenCalledTimes(3)
    emit()
    stream.stop()
    vi.advanceTimersByTime(INVALIDATION_INTERVAL_MS)
    expect(invalidate).toHaveBeenCalledTimes(3)
  })

  it('reconnects with backoff and refetches active queries when the stream is back', () => {
    const { stream, queryClient, last } = setup()
    const refresh = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    const statuses: string[] = []
    stream.onStatus((status) => statuses.push(status))
    stream.start(queryClient)
    const first = last()
    first.open()
    expect(refresh).not.toHaveBeenCalled()

    first.fail()
    expect(first.closed).toBe(true)
    expect(stream.status).toBe('reconnecting')
    vi.advanceTimersByTime(999)
    expect(FakeSource.instances).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(FakeSource.instances).toHaveLength(2)

    // A second failure before opening doubles the delay.
    last().fail()
    vi.advanceTimersByTime(1999)
    expect(FakeSource.instances).toHaveLength(2)
    vi.advanceTimersByTime(1)
    expect(FakeSource.instances).toHaveLength(3)

    last().open()
    expect(refresh).toHaveBeenCalledTimes(1)
    // Queries of pages that are not open are stale too: no filter.
    expect(refresh.mock.calls[0]?.[0]).toBeUndefined()
    expect(statuses).toEqual(['connecting', 'open', 'reconnecting', 'open'])

    // Events of a replaced source are ignored.
    const stale = vi.fn()
    stream.subscribe('account', stale)
    first.emit('account', '{"account_id":1}')
    expect(stale).not.toHaveBeenCalled()
  })

  it('refreshes the queries when the first attempts to open failed: events were missed since the page loaded', () => {
    const { stream, queryClient, last } = setup()
    const refresh = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    stream.start(queryClient)
    last().fail()
    vi.advanceTimersByTime(1000)
    last().open()
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('stops: closes the source and cancels a pending reconnect', () => {
    const { stream, queryClient, last } = setup()
    stream.start(queryClient)
    last().fail()
    stream.stop()
    vi.advanceTimersByTime(60_000)
    expect(FakeSource.instances).toHaveLength(1)
    expect(stream.status).toBe('idle')
  })
})
