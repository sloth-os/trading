/**
 * The event stream: one `EventSource` per tab on `GET /api/v1/stream`.
 *
 * Events are hints. Subscribers react to them, and registered invalidation rules mark the matching queries
 * stale so React Query refetches what is on screen. Nothing is replayed after a reconnect: instead every
 * query is marked stale and what is on screen is refetched, because REST is the source of truth.
 *
 * One session of a world sends several events in a row (orders, fills, the account, the world), and a world that runs
 * many sessions sends them faster than a page can be fetched. What events make stale is therefore collected for
 * `GATHER_MS`, and each query of it that is on screen is refetched once. Until its next refetch at least
 * `INVALIDATION_INTERVAL_MS` pass, and at least `RELIEF` times as long as this one took, so that many open pages cannot
 * overload a server. Events that come in the meantime share that next refetch: the last one always leads to one.
 */
import type { Query, QueryClient, QueryFilters, QueryKey } from '@tanstack/react-query'

import { API_BASE } from '../api/client'

/** Payloads of the events of the API design (section 3). */
export interface ServerEventMap {
  quote: { symbol: string; price: number; change_pct: number; ts: string; world_id: number }
  order: { account_id: number; order_id: number; status: string; symbol: string }
  fill: { account_id: number; order_id: number; fill_id: number; symbol: string; side: string; qty: string; price: string }
  /** `listed`: also what a list of accounts says about it has changed (its name, its status, its automation). */
  account: { account_id: number; listed?: boolean }
  /** Everything about a world that can change. */
  world: {
    world_id: number
    cursor_ts: string | null
    status: string
    phase?: string
    name?: string
    now_ts?: string
    last_session?: string | null
    end?: string | null
    speed?: number
  }
  /** A world or a competition was created, renamed or deleted, or somebody joined or left one. */
  lists: Record<string, never>
  job: { job_id: number; kind: string; status: string; progress: number | null; ref_type: string; ref_id: string | number }
  agent_run: { agent_id: number; run_id: number; status: string; step: number | null }
  proposal: { proposal_id: number; status: string }
  notification: { id: number; kind: string; title: string; ref_type: string; ref_id: string }
  /** The server changed between real and generated prices, or learned that real ones can be had. */
  market_mode: { data_mode: string }
  /** This tab was too slow to read its events, and some were left out. */
  missed: Record<string, never>
}

export type ServerEventKind = keyof ServerEventMap
export const SERVER_EVENT_KINDS: readonly ServerEventKind[] = [
  'quote',
  'order',
  'fill',
  'account',
  'world',
  'lists',
  'job',
  'agent_run',
  'proposal',
  'notification',
  'market_mode',
  'missed',
]

export type StreamStatus = 'idle' | 'connecting' | 'open' | 'reconnecting'

export type ServerEventHandler<K extends ServerEventKind> = (data: ServerEventMap[K]) => void
type AnyHandler = (kind: ServerEventKind, data: unknown) => void
/**
 * What is stale: the queries under a key, `except` those whose key goes on with one of these parts. With `later` they
 * are not refetched now, but when a component asks for them again: nothing on screen shows what has changed.
 */
export type Stale = QueryKey | { queryKey: QueryKey; except?: readonly string[]; later?: boolean }
/** Returns what an event makes stale; return nothing to skip. The query client serves to look at what is known. */
export type InvalidationRule<K extends ServerEventKind> = (data: ServerEventMap[K], queryClient: QueryClient) => readonly Stale[] | void
type AnyRule = (data: never, queryClient: QueryClient) => readonly Stale[] | void

interface EventSourceLike {
  readyState: number
  onopen: ((event: Event) => void) | null
  onerror: ((event: Event) => void) | null
  addEventListener(type: string, listener: (event: MessageEvent) => void): void
  close(): void
}
export type EventSourceFactory = (url: string) => EventSourceLike

/** Events of one session arrive within a few milliseconds of each other. */
export const GATHER_MS = 25
export const INVALIDATION_INTERVAL_MS = 500
/** A refetch that took one second is not repeated before three have passed since it began. */
export const RELIEF = 3
/** A refetch without an answer after this time does not hold up the next one. */
export const PATIENCE_MS = 10_000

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

interface Recent {
  again: boolean
  timer: ReturnType<typeof setTimeout> | undefined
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
  private readonly rules = new Map<ServerEventKind, Set<AnyRule>>()
  /** What the events of the last moment have made stale. */
  private gathered: Stale[] = []
  private gathering: ReturnType<typeof setTimeout> | null = null
  /** Queries refetched a moment ago, by their hash, and whether another event has come since. */
  private readonly recent = new Map<string, Recent>()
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

  /**
   * Open the stream (idempotent). The query client is used for invalidation and the refetch on reconnect.
   * `again`: it was open a moment ago, so what has happened since is refetched as after a lost connection.
   */
  start(queryClient?: QueryClient, { again = false }: { again?: boolean } = {}): void {
    if (queryClient) this.queryClient = queryClient
    if (this.source || this.timer) return
    this.attempts = 0
    this.everOpened = again
    this.connect()
  }

  /** Close the stream and forget the reconnect schedule. Subscriptions and rules are kept. */
  stop(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    if (this.gathering) clearTimeout(this.gathering)
    this.gathering = null
    this.gathered = []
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
    set.add(rule as AnyRule)
    return () => {
      set.delete(rule as AnyRule)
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
    const queryClient = this.queryClient
    if (!queryClient) return
    for (const rule of Array.from((this.rules.get(kind) ?? []))) {
      safely(() => {
        for (const stale of (rule as InvalidationRule<K>)(data, queryClient) ?? []) this.refresh(stale)
      })
    }
  }

  /** Refetch what is on screen of `stale`, together with what other events of this moment concern. */
  refresh(stale: Stale): void {
    this.gathered.push(stale)
    this.gathering ??= setTimeout(() => {
      this.gathering = null
      const gathered = this.gathered
      this.gathered = []
      const cache = this.queryClient?.getQueryCache()
      if (!cache) return
      const isLater = (item: Stale) => 'later' in item && item.later === true
      const queriesOf = (items: Stale[]) => new Set(items.flatMap((item) => cache.findAll(filtersOf(item))))
      const now = queriesOf(gathered.filter((item) => !isLater(item)))
      for (const query of now) this.renew(query)
      for (const query of queriesOf(gathered.filter(isLater))) {
        if (now.has(query)) continue
        if (query.state.fetchStatus === 'fetching') this.renew(query)
        else query.invalidate()
      }
    }, GATHER_MS)
  }

  private renew(query: Query): void {
    const earlier = this.recent.get(query.queryHash)
    // An answer on its way may be from before the event and would count as fresh.
    const underWay = query.state.fetchStatus !== 'idle'
    if (earlier || !query.isActive()) {
      if (earlier) earlier.again = true
      else if (underWay) void query.promise?.then(() => this.renew(query), () => undefined)
      query.invalidate() // whoever shows it next asks for it
      return
    }
    // The query client waits for a first answer instead of asking again, so it is asked for once more after it. A request
    // that waits for the network has yet to be sent.
    const entry: Recent = { again: query.state.fetchStatus === 'fetching' && query.state.data === undefined, timer: undefined }
    this.recent.set(query.queryHash, entry)
    const began = performance.now()
    let answered = false
    const next = () => {
      if (answered || this.recent.get(query.queryHash) !== entry) return // told already, or stopped meanwhile
      answered = true
      clearTimeout(entry.timer)
      const took = performance.now() - began
      entry.timer = setTimeout(() => {
        this.recent.delete(query.queryHash)
        if (entry.again) this.renew(query)
      }, Math.max(INVALIDATION_INTERVAL_MS, RELIEF * took) - took)
    }
    entry.timer = setTimeout(next, PATIENCE_MS)
    void this.queryClient?.invalidateQueries({ queryKey: query.queryKey, exact: true }).then(next, next)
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

function filtersOf(stale: Stale): QueryFilters {
  if (!('queryKey' in stale)) return { queryKey: stale }
  const { queryKey, except = [] } = stale
  return { queryKey, predicate: (query) => !except.includes(String(query.queryKey[queryKey.length])) }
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
