/**
 * Which queries every event refreshes. All queries that the pages use are on screen at once here; the table says what
 * each event does with them. What an event concerns but does not refetch is either written into the cache from the event
 * itself (`written`) or shows nothing that has changed and is only marked, so that the next page asks again (`later`).
 */
import { QueryClient, QueryObserver, type QueryKey } from '@tanstack/react-query'
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest'

import { registerCoreInvalidations } from '@/app/providers'
import { accountKeys, competitionKeys, marketKeys, notificationKeys, worldKeys } from '@/lib/query'
import { eventStream, GATHER_MS, type ServerEventKind, type ServerEventMap } from '@/lib/stream/eventStream'

import { tradeKeys } from './api'
import { registerSimulatorStreamRules } from './stream'
import { makeAccount, makePosition, makeWorld } from './testing'

const IN_GAME = 12
const LIVE = 13

/** Everything about one account. The first five and the preview depend on prices. */
const ofAccount = (id: number, name: string): Record<string, QueryKey> => ({
  [`${name} detail`]: tradeKeys.detail(id),
  [`${name} positions`]: tradeKeys.positions(id),
  [`${name} equity`]: tradeKeys.equity(id, '3m'),
  [`${name} performance`]: tradeKeys.performance(id),
  [`${name} habits`]: tradeKeys.habits(id),
  [`${name} preview`]: tradeKeys.preview(id, 'ticket'),
  [`${name} orders`]: tradeKeys.orders(id, { status: 'open' }),
  [`${name} order`]: tradeKeys.order(id, 345),
  [`${name} fills`]: tradeKeys.fills(id),
  [`${name} ledger`]: tradeKeys.ledger(id),
  [`${name} trades`]: tradeKeys.trades(id),
})

const KEYS: Record<string, QueryKey> = {
  worlds: worldKeys.list(),
  'game world': worldKeys.detail(2),
  accounts: accountKeys.list({ includeClosed: false }),
  'all accounts': accountKeys.list({ includeClosed: true }),
  ...ofAccount(IN_GAME, 'game'),
  ...ofAccount(LIVE, 'live'),
  'game quotes': marketKeys.scope('world', 2, 'quotes', 'SYN-ALFA'),
  'game bars': marketKeys.scope('world', 2, 'bars', 'SYN-ALFA'),
  'live quotes': marketKeys.scope('world', 1, 'quotes', 'AAPL'),
  competition: competitionKeys.detail(5),
  standings: competitionKeys.detail(5, 'standings'),
  notifications: notificationKeys.list(),
}
const starting = (...parts: string[]) => Object.keys(KEYS).filter((name) => parts.some((part) => name.startsWith(part)))
const PRICED = starting('game detail', 'game positions', 'game equity', 'game performance', 'game habits', 'game preview')
const LISTS = ['accounts', 'all accounts']
const WORLDS = ['worlds', 'game world']

const queryClient = new QueryClient()
let asked: string[] = []
let removeCore: () => void
beforeAll(() => {
  registerSimulatorStreamRules()
  removeCore = registerCoreInvalidations()
})
afterAll(() => removeCore())

class SilentSource {
  readyState = 1
  onopen = null
  onerror = null
  addEventListener(): void {}
  close(): void {}
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('EventSource', SilentSource)
  const game = makeAccount({ id: IN_GAME, world_id: 2 })
  const live = makeAccount({ id: LIVE, world_id: 1 })
  const data: Record<string, unknown> = { worlds: [makeWorld({ id: 1, kind: 'live' }), makeWorld()], 'game world': makeWorld(), accounts: [game, live], 'all accounts': [game, live], 'game detail': game, 'live detail': live, 'game positions': [makePosition()], 'live positions': [makePosition()] }
  for (const [name, queryKey] of Object.entries(KEYS)) {
    queryClient.setQueryData(queryKey, data[name] ?? 'old')
    const queryFn = () => {
      asked.push(name)
      return Promise.resolve(data[name] ?? 'new')
    }
    new QueryObserver(queryClient, { queryKey, queryFn, staleTime: Infinity }).subscribe(() => {})
  }
  eventStream.start(queryClient)
  asked = []
})
afterEach(() => {
  eventStream.stop()
  queryClient.clear()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

const MOVED = { world_id: 2, name: 'Time machine', cursor_ts: '2024-01-04T00:00:00Z', now_ts: '2024-01-04T21:00:00Z', last_session: '2024-01-04', end: null, speed: 1, status: 'paused', phase: 'idle' }
const ORDER = { order_id: 345, symbol: 'SYN-ALFA' }
const PRICE = { price: 188, change_pct: 0.01, ts: '2026-03-03T15:00:00Z' }

type Row<K extends ServerEventKind = ServerEventKind> = {
  event: string
  kind: K
  data: ServerEventMap[K]
  /** What the event refreshed when every rule worked on whole resources. */
  before: string[]
  now: string[]
  written?: string[]
  later?: string[]
  /** Not touched any more, because the event does not change it. */
  spared?: string[]
}
const row = <K extends ServerEventKind>(value: Row<K>): Row => value as unknown as Row
const ALL_ACCOUNTS = [...LISTS, ...starting('game ', 'live ').filter((name) => KEYS[name]?.[0] === 'accounts')]
const GAME = Object.keys(ofAccount(IN_GAME, 'game'))
const OWN_EVENTS = GAME.filter((name) => !PRICED.includes(name))
const OF_LIVE = Object.keys(ofAccount(LIVE, 'live'))

const TABLE: Row[] = [
  row({
    event: 'a session of a replay world',
    kind: 'world',
    data: MOVED,
    before: [...WORLDS, ...ALL_ACCOUNTS, 'game quotes', 'game bars', 'competition', 'standings'],
    now: [...PRICED, 'game quotes', 'game bars', 'competition', 'standings'],
    written: WORLDS,
    later: LISTS,
    // Orders, fills and bookings of the session have events of their own; the other account is in another world.
    spared: [...OWN_EVENTS, ...OF_LIVE],
  }),
  row({
    event: 'a session while the clock plays (the competition is asked for at intervals)',
    kind: 'world',
    data: { ...MOVED, status: 'running' },
    before: [...WORLDS, ...ALL_ACCOUNTS, 'game quotes', 'game bars'],
    now: [...PRICED, 'game quotes', 'game bars'],
    written: WORLDS,
    later: LISTS,
    spared: [...OWN_EVENTS, ...OF_LIVE],
  }),
  row({ event: 'a new price of a symbol that an account in the live world holds', kind: 'quote', data: { ...PRICE, symbol: 'AAPL', world_id: 1 }, before: [], now: ['live detail', 'live positions'] }),
  row({ event: 'a new price of a symbol that is only watched', kind: 'quote', data: { ...PRICE, symbol: 'MSFT', world_id: 1 }, before: [], now: [] }),
  row({ event: 'an order', kind: 'order', data: { ...ORDER, account_id: IN_GAME, status: 'new' }, before: [...GAME, ...LISTS], now: GAME, later: LISTS }),
  row({ event: 'a fill', kind: 'fill', data: { ...ORDER, account_id: IN_GAME, fill_id: 1, side: 'buy', qty: '1', price: '10' }, before: [...GAME, ...LISTS], now: GAME, later: LISTS }),
  row({ event: 'the books of an account', kind: 'account', data: { account_id: IN_GAME, listed: false }, before: ALL_ACCOUNTS, now: GAME, later: LISTS, spared: OF_LIVE }),
  row({ event: 'the name, status or automation of an account', kind: 'account', data: { account_id: IN_GAME, listed: true }, before: ALL_ACCOUNTS, now: [...GAME, ...LISTS], spared: OF_LIVE }),
  row({ event: 'a competition joined in another window', kind: 'lists', data: {}, before: [], now: [...WORLDS, ...LISTS, 'competition', 'standings'] }),
  row({
    event: 'the end of a competition',
    kind: 'notification',
    data: { id: 1, kind: 'competition_finished', title: 'Over', ref_type: 'competition', ref_id: '5' },
    before: [...WORLDS, ...ALL_ACCOUNTS, 'competition', 'standings', 'notifications'],
    now: [...WORLDS, ...ALL_ACCOUNTS, 'competition', 'standings', 'notifications'],
  }),
  row({ event: 'another kind of prices', kind: 'market_mode', data: { data_mode: 'synthetic' }, before: Object.keys(KEYS), now: Object.keys(KEYS) }),
  row({ event: 'events that were left out', kind: 'missed', data: {}, before: [], now: Object.keys(KEYS) }),
]

const sorted = (names: Iterable<string>) => [...new Set(names)].sort()

it.each(TABLE)('$event', async ({ kind, data, before, now, written = [], later = [], spared = [] }) => {
  eventStream.dispatch(kind, data)
  await vi.advanceTimersByTimeAsync(GATHER_MS)
  const marked = Object.keys(KEYS).filter((name) => queryClient.getQueryState(KEYS[name] as QueryKey)?.isInvalidated)
  expect(sorted(asked)).toEqual(sorted(now))
  expect(asked).toHaveLength(now.length) // each once
  expect(sorted(marked)).toEqual(sorted(later))
  if (written.length > 0) {
    expect(queryClient.getQueryData<{ now_ts: string }>(worldKeys.detail(2))?.now_ts).toBe(MOVED.now_ts)
    expect(queryClient.getQueryData<{ now_ts: string }[]>(worldKeys.list())?.[1]?.now_ts).toBe(MOVED.now_ts)
  }
  // Nothing that was refreshed before is left out without a reason in the table.
  if (before.length > 0) expect(sorted([...now, ...written, ...later, ...spared])).toEqual(sorted(before))
})

it('follows the prices only while somebody looks at the page', async () => {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  eventStream.dispatch('quote', { ...PRICE, symbol: 'AAPL', world_id: 1 })
  await vi.advanceTimersByTimeAsync(GATHER_MS)
  expect(asked).toEqual([])
  expect(queryClient.getQueryState(tradeKeys.positions(LIVE))?.isInvalidated).toBe(true) // asked for on return
  vi.restoreAllMocks()
})

it('asks for an account whose world is not known when any replay world moves', async () => {
  for (const name of ['accounts', 'all accounts', 'game detail']) queryClient.setQueryData(KEYS[name] as QueryKey, name === 'game detail' ? undefined : [])
  queryClient.removeQueries({ queryKey: KEYS['game detail'], exact: true })
  eventStream.dispatch('world', MOVED)
  await vi.advanceTimersByTimeAsync(GATHER_MS)
  expect(asked).toContain('game positions')
  expect(asked).not.toContain('live positions')
})
