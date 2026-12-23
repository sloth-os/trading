import { onlineManager, QueryClient, QueryObserver, type QueryKey } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { EventStreamClient, GATHER_MS, INVALIDATION_INTERVAL_MS, PATIENCE_MS, RELIEF } from './eventStream'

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

  /** A query on screen whose answers take `time()` ms; `asked` holds when each request began. */
  function onScreen(queryClient: QueryClient, queryKey: QueryKey, time: () => number = () => 0) {
    const asked: number[] = []
    const queryFn = () => {
      asked.push(performance.now())
      return new Promise<number>((resolve) => setTimeout(() => resolve(asked.length), time()))
    }
    queryClient.setQueryData(queryKey, 0)
    const close = new QueryObserver(queryClient, { queryKey, queryFn, staleTime: Infinity }).subscribe(() => {})
    return { asked, close, state: () => queryClient.getQueryState(queryKey) }
  }

  it('refetches the queries on screen that are registered for an event', async () => {
    const { stream, queryClient, last } = setup()
    const orders = onScreen(queryClient, ['orders', 'page'])
    const account = onScreen(queryClient, ['accounts', 12, 'detail'])
    const ledger = onScreen(queryClient, ['accounts', 12, 'ledger'])
    const other = onScreen(queryClient, ['accounts', 13, 'detail'])
    queryClient.setQueryData(['orders', 'hidden'], 0)
    stream.invalidateOn('order', (event) => [['orders'], { queryKey: ['accounts', event.account_id], except: ['ledger'] }])
    stream.invalidateOn('quote', () => undefined)
    stream.start(queryClient)
    last().open()
    last().emit('quote', '{"symbol":"MSFT","price":1,"change_pct":0,"ts":"2026-01-02T15:00:00Z","world_id":1}')
    last().emit('order', '{"account_id":12,"order_id":1,"status":"new","symbol":"MSFT"}')
    await vi.advanceTimersByTimeAsync(GATHER_MS)
    expect([orders, account, ledger, other].map((query) => query.asked.length)).toEqual([1, 1, 0, 0])
    // Nobody sees this one now: it is fetched when it is shown.
    expect(queryClient.getQueryState(['orders', 'hidden'])?.isInvalidated).toBe(true)
  })

  it('refetches once for all events of a moment, and once more for all that follow closely', async () => {
    const { stream, queryClient, last } = setup()
    const { asked } = onScreen(queryClient, ['accounts', 'list'])
    stream.invalidateOn('account', () => [['accounts']])
    stream.invalidateOn('order', () => [['accounts', 'list']])
    stream.start(queryClient)
    last().open()
    const emit = () => last().emit('account', '{"account_id":12}')
    for (let session = 0; session < 20; session += 1) emit()
    last().emit('order', '{"account_id":12,"order_id":1,"status":"new","symbol":"MSFT"}')
    await vi.advanceTimersByTimeAsync(GATHER_MS)
    expect(asked).toHaveLength(1)
    emit()
    await vi.advanceTimersByTimeAsync(INVALIDATION_INTERVAL_MS - 2)
    expect(asked).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(2)
    expect(asked).toHaveLength(2)
    // Nothing came in the meantime: no further request, and the next event is answered at once again.
    await vi.advanceTimersByTimeAsync(INVALIDATION_INTERVAL_MS * 3)
    expect(asked).toHaveLength(2)
    emit()
    await vi.advanceTimersByTimeAsync(GATHER_MS)
    expect(asked).toHaveLength(3)
    emit()
    stream.stop()
    await vi.advanceTimersByTimeAsync(INVALIDATION_INTERVAL_MS * 3)
    expect(asked).toHaveLength(3)
  })

  it('asks a slow server less often, never twice at a time, and always after the last event', async () => {
    const { stream, queryClient, last } = setup()
    const slow = onScreen(queryClient, ['accounts', 'slow'], () => 1_000)
    const quick = onScreen(queryClient, ['accounts', 'quick'], () => 20)
    stream.invalidateOn('account', () => [['accounts']])
    stream.start(queryClient)
    last().open()
    let final = 0
    for (let time = 0; time < 10_000; time += 100) {
      last().emit('account', '{"account_id":12}')
      final = performance.now()
      await vi.advanceTimersByTimeAsync(100)
    }
    await vi.advanceTimersByTimeAsync(10_000)
    const pauses = (asked: number[]) => asked.slice(1).map((time, index) => time - (asked[index] as number))
    expect(Math.min(...pauses(slow.asked))).toBeGreaterThanOrEqual(RELIEF * 1_000)
    expect(Math.min(...pauses(quick.asked))).toBeGreaterThanOrEqual(INVALIDATION_INTERVAL_MS)
    // Each has its own pace: the slow one does not hold up the other.
    expect(slow.asked.length).toBeGreaterThanOrEqual(4)
    expect(quick.asked.length).toBeGreaterThanOrEqual(18)
    for (const { asked, state } of [slow, quick]) {
      expect(asked.at(-1)).toBeGreaterThanOrEqual(final)
      expect(state()?.isInvalidated).toBe(false)
    }
  })

  it('goes on after a refetch that failed or got no answer', async () => {
    const { stream, queryClient, last } = setup()
    const lost = onScreen(queryClient, ['accounts', 'lost'], () => 10 * PATIENCE_MS)
    let failures = 0
    queryClient.setQueryData(['accounts', 'failing'], 0)
    new QueryObserver(queryClient, { queryKey: ['accounts', 'failing'], queryFn: () => Promise.reject(new Error(String((failures += 1)))), retry: false, staleTime: Infinity }).subscribe(() => {})
    stream.invalidateOn('account', () => [['accounts']])
    stream.start(queryClient)
    last().open()
    for (let turn = 0; turn < 2; turn += 1) {
      last().emit('account', '{"account_id":12}')
      await vi.advanceTimersByTimeAsync(RELIEF * PATIENCE_MS + GATHER_MS)
    }
    expect(lost.asked).toHaveLength(2)
    expect(failures).toBe(2)
  })

  it('leaves what is only out of date and not shown for later, unless an answer from before is on its way', async () => {
    const { stream, queryClient, last } = setup()
    const list = onScreen(queryClient, ['accounts', 'list'], () => 100)
    stream.invalidateOn('order', () => [{ queryKey: ['accounts'], later: true }])
    stream.invalidateOn('account', () => [['accounts', 'list']])
    stream.start(queryClient)
    last().open()
    const order = () => last().emit('order', '{"account_id":12,"order_id":1,"status":"new","symbol":"MSFT"}')
    order()
    await vi.advanceTimersByTimeAsync(5_000)
    expect(list.asked).toHaveLength(0)
    expect(list.state()?.isInvalidated).toBe(true)
    // The same event with a rule that wants it now.
    last().emit('account', '{"account_id":12}')
    order()
    await vi.advanceTimersByTimeAsync(GATHER_MS + 50)
    expect(list.asked).toHaveLength(1)
    order() // while the answer is on its way
    await vi.advanceTimersByTimeAsync(5_000)
    expect(list.asked).toHaveLength(2)
  })

  it('rests while a page that never loaded waits for the network, and asks once when it is back', async () => {
    const { stream, queryClient, last } = setup()
    stream.invalidateOn('order', () => [['accounts']])
    stream.start(queryClient)
    last().open()
    queryClient.mount() // follows the state of the network
    onlineManager.setOnline(false)
    const queryFn = vi.fn(() => Promise.resolve('now'))
    const observer = new QueryObserver(queryClient, { queryKey: ['accounts'], queryFn })
    const close = observer.subscribe(() => {})
    const asked = vi.spyOn(queryClient, 'invalidateQueries')
    last().emit('order', '{"account_id":12}')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(asked).toHaveBeenCalledTimes(1)
    expect(queryFn).not.toHaveBeenCalled()
    onlineManager.setOnline(true)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(observer.getCurrentResult().data).toBe('now')
    expect(queryFn).toHaveBeenCalledTimes(1)
    close()
    queryClient.unmount()
    stream.stop()
  })

  it('shows the state after the last event, or knows that it does not, whatever happened before', async () => {
    // Pages open and close, answers take their time and fail, and the server reads its state at any moment in between.
    for (let seed = 1; seed <= 150; seed += 1) {
      let random = seed
      const chance = () => (random = (random * 48_271) % 2_147_483_647) / 2_147_483_647
      const { stream, queryClient, last } = setup()
      const version: Record<string, number> = { now: 1, later: 1 }
      const changed: Record<string, number> = {}
      let reliable = false
      stream.invalidateOn('order', () => [['now']])
      stream.invalidateOn('fill', () => [{ queryKey: ['later'], later: true }])
      stream.start(queryClient)
      last().open()
      const pause = (time: number) => new Promise((resolve) => setTimeout(resolve, time))
      const queryFn = async ({ queryKey }: { queryKey: QueryKey }) => {
        await pause(chance() * 800)
        const seen = version[String(queryKey[0])]
        await pause(chance() * 800)
        if (!reliable && chance() < 0.2) throw new Error('down')
        return seen
      }
      const open: (() => void)[] = []
      const show = (key: string) => open.push(new QueryObserver(queryClient, { queryKey: [key, Math.floor(chance() * 20)], queryFn, staleTime: 15_000, retry: 1 }).subscribe(() => {}))
      for (let turn = 0; turn < 25; turn += 1) {
        const [what, key] = [chance(), chance() < 0.7 ? 'now' : 'later']
        if (what < 0.25) show(key)
        else if (what < 0.45) open.pop()?.()
        else {
          version[key] = (version[key] as number) + 1
          changed[key] = Date.now()
          last().emit(key === 'now' ? 'order' : 'fill', '{"account_id":12}')
        }
        reliable = turn > 20
        await vi.advanceTimersByTimeAsync(chance() * 1_500)
      }
      await vi.advanceTimersByTimeAsync(60_000)
      for (const query of queryClient.getQueryCache().getAll()) {
        const key = String(query.queryKey[0])
        const { data, isInvalidated, status, errorUpdatedAt } = query.state
        // Whoever opens it asks; or it says that it could not be refreshed, and nothing has happened since.
        const known = query.isActive() ? (isInvalidated && key === 'later') || (status === 'error' && errorUpdatedAt > (changed[key] ?? 0)) : isInvalidated || data === undefined
        if (!known) expect({ seed, key, shown: data }).toEqual({ seed, key, shown: version[key] })
      }
      stream.stop()
      queryClient.clear()
    }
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

  it.each([
    { again: true, refreshed: 1 },
    { again: false, refreshed: 0 },
  ])('started once more with again: $again, it refreshes the queries $refreshed times', ({ again, refreshed }) => {
    const { stream, queryClient, last } = setup()
    const refresh = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    stream.start(queryClient)
    last().open()
    stream.stop()
    stream.start(queryClient, { again })
    last().open()
    expect(refresh).toHaveBeenCalledTimes(refreshed)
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
