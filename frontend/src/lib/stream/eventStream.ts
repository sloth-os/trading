/**
 * The event stream: one `EventSource` per tab on `GET /api/v1/stream`.
 *
 * Events are hints. Subscribers react to them, and registered invalidation rules mark the matching queries
 * stale so React Query refetches what is on screen. Nothing is replayed after a reconnect: instead every
 * query is marked stale and what is on screen is refetched, because REST is the source of truth.
 *
 * A world that runs many sessions at once sends events faster than a page can be fetched. The first event of a
 * query refetches it at once; those that follow within `INVALIDATION_INTERVAL_MS` share one refetch at its end.
 */
import { hashKey, type QueryClient, type QueryKey } from '@tanstack/react-query'

import { API_BASE } from '../api/client'

/** Payloads of the events of the API design (section 3). */
export interface ServerEventMap {
  quote: { symbol: string; price: number; change_pct: number; ts: string; world_id: number }
  order: { account_id: number; order_id: number; status: string; symbol: string }
  fill: { account_id: number; order_id: number; fill_id: number; symbol: string; side: string; qty: string; price: string }
  account: { account_id: number }
  world: { world_id: number; cursor_ts: string | null; status: string }
  job: { job_id: number; kind: string; status: string; progress: number | null; ref_type: string; ref_id: string | number }
  agent_run: { agent_id: number; run_id: number; status: string; step: number | null }
  proposal: { proposal_id: number; status: string }
  notification: { id: number; kind: string; title: string; ref_type: string; ref_id: string }
  /** The server changed between real and generated prices, or learned that real ones can be had. */
  market_mode: { data_mode: string }
}

export type ServerEventKind = keyof ServerEventMap
export const SERVER_EVENT_KINDS: readonly ServerEventKind[] = [
  'quote',
  'order',
  'fill',
  'account',
  'world',
  'job',
  'agent_run',
  'proposal',
  'notification',
  'market_mode',
]

export type StreamStatus = 'idle' | 'connecting' | 'open' | 'reconnecting'

export type ServerEventHandler<K extends ServerEventKind> = (data: ServerEventMap[K]) => void
type AnyHandler = (kind: ServerEventKind, data: unknown) => void
/** Returns the query keys (prefixes) to invalidate for an event; return nothing to skip. */
export type InvalidationRule<K extends ServerEventKind> = (data: ServerEventMap[K]) => readonly QueryKey[] | void

interface EventSourceLike {
  readyState: number
  onopen: ((event: Event) => void) | null
  onerror: ((event: Event) => void) | null
  addEventListener(type: string, listener: (event: MessageEvent) => void): void
  close(): void
}
export type EventSourceFactory = (url: string) => EventSourceLike

export const INVALIDATION_INTERVAL_MS = 500

export interface EventStreamOptions {
  url?: string
  /** Replace the browser's EventSource (tests). */
  createSource?: EventSourceFactory
  /** First reconnect delay in milliseconds; doubles up to `maxDelay`. */
  baseDelay?: number
  maxDelay?: number
  /** Random 0..1 source for jitter (tests pass a constant). */
  random?: () => number
}

export class EventStreamClient {
  private readonly url: string
  private readonly createSource: EventSourceFactory
  private readonly baseDelay: number
  private readonly maxDelay: number
  private readonly random: () => number

  private source: EventSourceLike | null = null
  private timer: ReturnType<typeof setTimeout> | null = null
  private attempts = 0
  private everOpened = false
  private queryClient: QueryClient | null = null
  private currentStatus: StreamStatus = 'idle'

  private readonly handlers = new Map<ServerEventKind, Set<(data: never) => void>>()
  private readonly anyHandlers = new Set<AnyHandler>()
  private readonly rules = new Map<ServerEventKind, Set<(data: never) => readonly QueryKey[] | void>>()
  /** Queries refetched a moment ago, by the hash of their key, and whether another event has come since. */
  private readonly recent = new Map<string, { again: boolean; timer: ReturnType<typeof setTimeout> }>()
  private readonly statusListeners = new Set<(status: StreamStatus) => void>()

  constructor(options: EventStreamOptions = {}) {
    this.url = options.url ?? `${API_BASE}/stream`
    this.createSource = options.createSource ?? ((url) => new EventSource(url, { withCredentials: true }))
    this.baseDelay = options.baseDelay ?? 1000
    this.maxDelay = options.maxDelay ?? 30_000
    this.random = options.random ?? Math.random
  }

  get status(): StreamStatus {
    return this.currentStatus
  }

  /** Open the stream (idempotent). The query client is used for invalidation and the refetch on reconnect. */
  start(queryClient?: QueryClient): void {
    if (queryClient) this.queryClient = queryClient
    if (this.source || this.timer) return
    this.attempts = 0
    this.everOpened = false
    this.connect()
  }

  /** Close the stream and forget the reconnect schedule. Subscriptions and rules are kept. */
  stop(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    for (const { timer } of this.recent.values()) clearTimeout(timer)
    this.recent.clear()
    this.source?.close()
    this.source = null
    this.setStatus('idle')
  }

  /** Listen to one kind of event. Returns the unsubscribe function. */
  subscribe<K extends ServerEventKind>(kind: K, handler: ServerEventHandler<K>): () => void {
    let set = this.handlers.get(kind)
    if (!set) {
      set = new Set()
      this.handlers.set(kind, set)
    }
    set.add(handler as (data: never) => void)
    return () => {
      set.delete(handler as (data: never) => void)
    }
  }

  /** Listen to every event. */
  subscribeAll(handler: AnyHandler): () => void {
    this.anyHandlers.add(handler)
    return () => {
      this.anyHandlers.delete(handler)
    }
  }

  /**
   * Register which queries an event makes stale:
   * `stream.invalidateOn('order', (e) => [orderKeys.all, accountKeys.detail(e.account_id)])`.
   */
  invalidateOn<K extends ServerEventKind>(kind: K, rule: InvalidationRule<K>): () => void {
    let set = this.rules.get(kind)
    if (!set) {
      set = new Set()
      this.rules.set(kind, set)
    }
    set.add(rule as (data: never) => readonly QueryKey[] | void)
    return () => {
      set.delete(rule as (data: never) => readonly QueryKey[] | void)
    }
  }

  onStatus(listener: (status: StreamStatus) => void): () => void {
    this.statusListeners.add(listener)
    return () => {
      this.statusListeners.delete(listener)
    }
  }

  /** Deliver an event to subscribers and rules. Public so tests and optimistic code can inject events. */
  dispatch<K extends ServerEventKind>(kind: K, data: ServerEventMap[K]): void {
    for (const handler of Array.from((this.handlers.get(kind) ?? []))) {
      safely(() => (handler as ServerEventHandler<K>)(data))
    }
    for (const handler of Array.from(this.anyHandlers)) {
      safely(() => handler(kind, data))
    }
    if (!this.queryClient) return
    for (const rule of Array.from((this.rules.get(kind) ?? []))) {
      safely(() => {
        const keys = (rule as InvalidationRule<K>)(data)
        for (const queryKey of keys ?? []) this.invalidate(queryKey)
      })
    }
  }

  private invalidate(queryKey: QueryKey): void {
    const id = hashKey(queryKey)
    const earlier = this.recent.get(id)
    if (earlier) {
      earlier.again = true
      return
    }
    const timer = setTimeout(() => {
      const again = this.recent.get(id)?.again
      this.recent.delete(id)
      if (again) this.invalidate(queryKey)
    }, INVALIDATION_INTERVAL_MS)
    this.recent.set(id, { again: false, timer })
    void this.queryClient?.invalidateQueries({ queryKey })
  }

  private connect(): void {
    this.timer = null
    this.setStatus(this.everOpened || this.attempts > 0 ? 'reconnecting' : 'connecting')
    let source: EventSourceLike
    try {
      source = this.createSource(this.url)
    } catch {
      this.scheduleReconnect()
      return
    }
    this.source = source
    source.onopen = () => {
      if (this.source !== source) return
      const missed = this.everOpened || this.attempts > 0
      this.everOpened = true
      this.attempts = 0
      this.setStatus('open')
      // Events may have been missed while disconnected, also for pages that are not open right now.
      if (missed) void this.queryClient?.invalidateQueries()
    }
    source.onerror = () => {
      if (this.source !== source) return
      // Take over from the browser's own retry so the backoff is ours and a closed stream is retried too.
      source.close()
      this.source = null
      this.scheduleReconnect()
    }
    for (const kind of SERVER_EVENT_KINDS) {
      source.addEventListener(kind, (event) => {
        if (this.source !== source) return
        let data: unknown
        try {
          data = JSON.parse(String(event.data))
        } catch {
          return
        }
        this.dispatch(kind, data as never)
      })
    }
  }

  private scheduleReconnect(): void {
    this.setStatus('reconnecting')
    const exponential = Math.min(this.maxDelay, this.baseDelay * 2 ** this.attempts)
    const delay = Math.round(exponential * (0.5 + this.random() * 0.5))
    this.attempts += 1
    this.timer = setTimeout(() => this.connect(), delay)
  }

  private setStatus(status: StreamStatus): void {
    if (status === this.currentStatus) return
    this.currentStatus = status
    for (const listener of Array.from(this.statusListeners)) safely(() => listener(status))
  }
}

function safely(run: () => void): void {
  try {
    run()
  } catch (error) {
    // One faulty subscriber must not stop the others.
    console.error('event stream handler failed', error)
  }
}

/** The tab's stream. Started by the session provider after sign-in and stopped on sign-out. */
export const eventStream = new EventStreamClient()
