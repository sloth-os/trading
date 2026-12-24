/** Market data as of the selected world, and the user's watchlists. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useRef } from 'react'

import { api, unwrap } from '@/lib/api/client'
import { useEventStream } from '@/lib/hooks'
import { createKeys, keepPreviousWithin, marketKeys } from '@/lib/query'

import { LIVE_WORLD_ID, type Bars, type Fundamentals, type Indicators, type Instrument, type MarketClock, type News, type Overview, type Page, type Quote, type Quotes, type Watchlist } from '../trade/types'
import type { ScreenRequest, ScreenResult } from './screen'

export const watchlistKeys = createKeys('watchlists')

/** Every market read is keyed by world: a replay world that advances invalidates `['market', 'world', id]`. */
const worldScope = (worldId: number, ...rest: readonly unknown[]) => marketKeys.scope('world', worldId, ...rest)

export const MAX_QUOTE_SYMBOLS = 50

async function fetchQuotes(symbols: readonly string[], world: number): Promise<Quotes> {
  const requests: Promise<Quotes>[] = []
  for (let from = 0; from < symbols.length; from += MAX_QUOTE_SYMBOLS) {
    requests.push(unwrap(api.GET('/api/v1/market/quotes', { params: { query: { symbols: symbols.slice(from, from + MAX_QUOTE_SYMBOLS).join(','), world_id: world } } })))
  }
  const answers = await Promise.all(requests)
  return { world_id: world, quotes: answers.flatMap((answer) => answer.quotes), missing: answers.flatMap((answer) => answer.missing) }
}

/** The change in dollars that goes with one in percent. A new day has another previous close than the cached answer. */
function changeOf(price: number, changePct: number | null): number | null {
  return changePct === null ? null : price - price / (1 + changePct)
}

/**
 * Latest quotes of some symbols, asked for in as many requests as the server's limit requires. In the live world the request also registers the caller's interest, so
 * `quote` events arrive for these symbols; they are patched into the cached answer as they come.
 */
export function useQuotes(symbols: readonly string[], worldId: number | null) {
  const world = worldId ?? LIVE_WORLD_ID
  const list = useMemo(() => Array.from(new Set(symbols.map((symbol) => symbol.toUpperCase()))).sort(), [symbols])
  const joined = list.join(',')
  const queryClient = useQueryClient()

  useEventStream(
    'quote',
    (event) => {
      if (event.world_id !== world) return
      queryClient.setQueriesData<Quotes>({ queryKey: worldScope(world, 'quotes') }, (current) => {
        if (!current || !current.quotes.some((quote) => quote.symbol === event.symbol)) return current
        return {
          ...current,
          quotes: current.quotes.map((quote) =>
            quote.symbol === event.symbol && !(Date.parse(event.ts) < Date.parse(quote.ts))
              ? { ...quote, price: event.price, change_pct: event.change_pct, change: changeOf(event.price, event.change_pct), ts: event.ts }
              : quote,
          ),
        }
      })
    },
    list.length > 0,
  )

  const query = useQuery({
    queryKey: worldScope(world, 'quotes', joined),
    queryFn: () => fetchQuotes(list, world),
    enabled: worldId !== null && list.length > 0,
    placeholderData: keepPreviousWithin(worldScope(world, 'quotes')),
    // Keeps the interest in these symbols alive on the server and covers a missed event.
    refetchInterval: world === LIVE_WORLD_ID ? 30_000 : false,
  })
  const bySymbol = useMemo(() => new Map<string, Quote>((query.data?.quotes ?? []).map((quote) => [quote.symbol, quote])), [query.data])
  return { ...query, bySymbol }
}

export function useQuote(symbol: string | null, worldId: number | null) {
  const symbols = useMemo(() => (symbol ? [symbol] : []), [symbol])
  const result = useQuotes(symbols, worldId)
  const quote = symbol ? (result.bySymbol.get(symbol.toUpperCase()) ?? null) : null
  // The previous symbol's answer says nothing about this one: it is still loading.
  return { ...result, quote, isPending: result.isPending || (result.isPlaceholderData && quote === null) }
}

/** How soon a chart asks again while its history is on its way. */
const BARS_LOADING_MS = 2_000

/**
 * Daily bars for a chart. At the first use of a symbol the newest ones come first, before their splits are checked and
 * before the older history is there (`preliminary`, `loading`); the query then asks again until all have arrived.
 */
export function useBars(symbol: string | null, worldId: number | null, limit: number) {
  const world = worldId ?? LIVE_WORLD_ID
  return useQuery({
    queryKey: worldScope(world, 'bars', symbol, limit),
    queryFn: (): Promise<Bars> => unwrap(api.GET('/api/v1/market/bars', { params: { query: { symbol: symbol as string, timeframe: '1d', limit, preliminary: true, world_id: world } } })),
    enabled: worldId !== null && Boolean(symbol),
    placeholderData: keepPreviousWithin(worldScope(world, 'bars', symbol)),
    staleTime: 60_000,
    refetchInterval: (query) => (query.state.data?.loading ? BARS_LOADING_MS : false),
  })
}

/**
 * The price line of the current session, or of the last one before the open. Only the live world has one. It waits for
 * `ready`: a source answers one request at a time, and the daily chart comes first.
 */
export function useIntraday(symbol: string | null, worldId: number | null, ready: boolean) {
  return useQuery({
    queryKey: worldScope(LIVE_WORLD_ID, 'intraday', symbol),
    queryFn: (): Promise<Bars> => unwrap(api.GET('/api/v1/market/bars', { params: { query: { symbol: symbol as string, timeframe: '1m', limit: 1500, world_id: LIVE_WORLD_ID } } })),
    enabled: ready && worldId === LIVE_WORLD_ID && Boolean(symbol),
    refetchInterval: 60_000,
    staleTime: 30_000,
  })
}

export interface IndicatorExpression {
  name: string
  expr: string
}

export function useIndicators(symbol: string | null, worldId: number | null, expressions: readonly IndicatorExpression[], limit: number) {
  const world = worldId ?? LIVE_WORLD_ID
  return useQuery({
    queryKey: worldScope(world, 'indicators', symbol, limit, expressions),
    queryFn: (): Promise<Indicators> =>
      unwrap(api.POST('/api/v1/market/indicators', { body: { symbol: symbol as string, world_id: world, timeframe: '1d', limit, expressions: expressions.map((item) => ({ name: item.name, expr: item.expr })) } })),
    enabled: worldId !== null && Boolean(symbol) && expressions.length > 0,
    placeholderData: keepPreviousWithin(worldScope(world, 'indicators', symbol)),
    staleTime: 60_000,
    retry: false,
  })
}

export function useInstrument(symbol: string | null, worldId: number | null) {
  const world = worldId ?? LIVE_WORLD_ID
  return useQuery({
    queryKey: worldScope(world, 'instrument', symbol),
    queryFn: (): Promise<Instrument> => unwrap(api.GET('/api/v1/market/instruments/{symbol}', { params: { path: { symbol: symbol as string }, query: { world_id: world } } })),
    enabled: worldId !== null && Boolean(symbol),
    staleTime: 5 * 60_000,
  })
}

export function useNews(symbol: string | null, worldId: number | null, limit = 10) {
  const world = worldId ?? LIVE_WORLD_ID
  return useQuery({
    queryKey: worldScope(world, 'news', symbol, limit),
    queryFn: (): Promise<News[]> => unwrap(api.GET('/api/v1/market/news', { params: { query: { symbol: symbol as string, limit, world_id: world } } })),
    enabled: worldId !== null && Boolean(symbol),
    staleTime: 5 * 60_000,
  })
}

export function useFundamentals(symbol: string | null, worldId: number | null) {
  const world = worldId ?? LIVE_WORLD_ID
  return useQuery({
    queryKey: worldScope(world, 'fundamentals', symbol),
    queryFn: (): Promise<Fundamentals> => unwrap(api.GET('/api/v1/market/fundamentals/{symbol}', { params: { path: { symbol: symbol as string }, query: { world_id: world } } })),
    enabled: worldId !== null && Boolean(symbol),
    staleTime: 5 * 60_000,
  })
}

/**
 * How long to wait before the overview is asked for again, after so many `answers` with prices still to come. They arrive
 * within seconds of each other. When they do not come for a minute, the sources are silent: then it asks less often. With
 * all prices there, the server's poller sets the pace.
 */
export function overviewPause(loading: number, answers: number, live: boolean): number | false {
  if (loading > 0) return answers < 20 ? 3_000 : 15_000
  return live ? 60_000 : false
}

export function useOverview(worldId: number | null) {
  const world = worldId ?? LIVE_WORLD_ID
  /** The number of answers when no price was on its way, or when the page was opened. */
  const complete = useRef<number | null>(null)
  return useQuery({
    queryKey: worldScope(world, 'overview'),
    queryFn: (): Promise<Overview> => unwrap(api.GET('/api/v1/market/overview', { params: { query: { world_id: world } } })),
    enabled: worldId !== null,
    refetchInterval: ({ state }) => {
      const loading = state.data?.loading ?? 0
      if (loading === 0 || complete.current === null) complete.current = state.dataUpdateCount
      return overviewPause(loading, state.dataUpdateCount - complete.current, world === LIVE_WORLD_ID)
    },
  })
}

export function useMarketClock(worldId: number | null) {
  const world = worldId ?? LIVE_WORLD_ID
  return useQuery({
    queryKey: worldScope(world, 'clock'),
    queryFn: (): Promise<MarketClock> => unwrap(api.GET('/api/v1/market/clock', { params: { query: { world_id: world } } })),
    enabled: worldId !== null,
    refetchInterval: world === LIVE_WORLD_ID ? 60_000 : false,
  })
}

/** While histories are being fetched the answer is incomplete: ask again until every symbol is there. */
const SCREEN_POLL_MS = 5_000

/**
 * Run a screen. Its key lies outside the world's scope on purpose: a screen is a heavy, rate-limited read, so a
 * running replay clock does not repeat it with every session; the page says when the result is out of date.
 */
export function useScreen(request: ScreenRequest | null) {
  return useQuery({
    queryKey: marketKeys.scope('screen', request),
    queryFn: (): Promise<ScreenResult> => unwrap(api.POST('/api/v1/market/screen', { body: request as ScreenRequest })),
    enabled: request !== null,
    staleTime: Infinity,
    refetchInterval: (query) => (query.state.data?.loading ? SCREEN_POLL_MS : false),
    retry: false,
  })
}

/* ---- Watchlists ---- */

export type WatchlistTarget = { id: number } | { name: string }

async function fetchWatchlists(): Promise<Watchlist[]> {
  return ((await unwrap(api.GET('/api/v1/watchlists'))) as Page<Watchlist>).items
}

function appendToWatchlist(id: number, symbols: readonly string[]): Promise<Watchlist> {
  return unwrap(api.POST('/api/v1/watchlists/{watchlist_id}/items', { params: { path: { watchlist_id: id } }, body: { symbols: [...symbols] } }))
}

/** Add symbols to a list, or to a new one. The server appends: what the list holds by then stays. */
function addToWatchlist({ target, symbols }: { target: WatchlistTarget; symbols: readonly string[] }): Promise<Watchlist> {
  if ('id' in target) return appendToWatchlist(target.id, symbols)
  return unwrap(api.POST('/api/v1/watchlists', { body: { name: target.name, symbols: [...symbols] } }))
}

export function useWatchlists() {
  return useQuery({
    queryKey: watchlistKeys.list(),
    queryFn: fetchWatchlists,
  })
}

export function useWatchlistMutations() {
  const queryClient = useQueryClient()
  const done = () => {
    void queryClient.invalidateQueries({ queryKey: watchlistKeys.all })
    void queryClient.invalidateQueries({ queryKey: marketKeys.all, predicate: (query) => query.queryKey.includes('overview') })
  }
  const create = useMutation({
    mutationFn: (input: { name: string; symbols?: string[] }): Promise<Watchlist> => unwrap(api.POST('/api/v1/watchlists', { body: input })),
    onSuccess: done,
  })
  const rename = useMutation({
    mutationFn: ({ id, name }: { id: number; name: string }): Promise<Watchlist> =>
      unwrap(api.PATCH('/api/v1/watchlists/{watchlist_id}', { params: { path: { watchlist_id: id } }, body: { name } })),
    onSuccess: done,
  })
  const remove = useMutation({
    mutationFn: (id: number) => unwrap(api.DELETE('/api/v1/watchlists/{watchlist_id}', { params: { path: { watchlist_id: id } } })),
    onSuccess: done,
  })
  const addSymbol = useMutation({
    mutationFn: ({ id, symbol }: { id: number; symbol: string }): Promise<Watchlist> =>
      unwrap(api.PUT('/api/v1/watchlists/{watchlist_id}/items/{symbol}', { params: { path: { watchlist_id: id, symbol } } })),
    onSuccess: done,
  })
  const removeSymbol = useMutation({
    mutationFn: ({ id, symbol }: { id: number; symbol: string }): Promise<Watchlist> =>
      unwrap(api.DELETE('/api/v1/watchlists/{watchlist_id}/items/{symbol}', { params: { path: { watchlist_id: id, symbol } } })),
    onSuccess: done,
  })
  const addSymbols = useMutation({ mutationFn: addToWatchlist, onSuccess: done })
  return { create, rename, remove, addSymbol, addSymbols, removeSymbol }
}
