/** Queries and mutations of backtests. A backtest is a job: progress arrives over the event stream. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import { useEventStream } from '@/lib/hooks'
import { createKeys } from '@/lib/query'

import type { Paged } from '../strategies/types'
import type { Bars } from '../trade/types'
import { dayOf } from './result'
import { isActive, type Artifacts, type Backtest, type BacktestDetail, type BacktestConfig, type RunStatus } from './types'

export const backtestKeys = createKeys('backtests')

export interface BacktestListParams {
  strategyId?: number
  status?: RunStatus
  cursor?: string
  limit?: number
}

const TERMINAL = new Set(['done', 'failed', 'canceled'])

/**
 * Keep a job-backed resource fresh from `job` events: progress is written straight into the cached row,
 * and the row is refetched when the job ends. Shared by backtests and optimizations.
 */
export function useJobProgress<T extends { id: number; progress: number; status: RunStatus }>(refType: string, detailKey: (id: number) => readonly unknown[], listKey: readonly unknown[]): void {
  const queryClient = useQueryClient()
  useEventStream('job', (event) => {
    if (event.ref_type !== refType) return
    const id = Number(event.ref_id)
    if (!Number.isFinite(id)) return
    if (TERMINAL.has(event.status)) {
      void queryClient.invalidateQueries({ queryKey: detailKey(id) })
      void queryClient.invalidateQueries({ queryKey: listKey })
      return
    }
    const patch = (row: T): T => ({ ...row, status: event.status === 'running' ? 'running' : row.status, progress: Math.max(row.progress, event.progress ?? 0) })
    queryClient.setQueryData<T>(detailKey(id), (row) => (row ? patch(row) : row))
    queryClient.setQueriesData<Paged<T>>({ queryKey: listKey }, (page) => (page?.items ? { ...page, items: page.items.map((row) => (row.id === id ? patch(row) : row)) } : page))
  })
}

export function useBacktests(params: BacktestListParams = {}) {
  useJobProgress<Backtest>('backtest', backtestKeys.detail, backtestKeys.lists())
  return useQuery({
    queryKey: backtestKeys.list(params),
    queryFn: (): Promise<Paged<Backtest>> => unwrap(api.GET('/api/v1/backtests', { params: { query: { strategy_id: params.strategyId, status: params.status, limit: params.limit ?? 25, cursor: params.cursor } } })),
    placeholderData: keepPreviousData,
    // Events are hints; polling while something runs covers a stream that is reconnecting.
    refetchInterval: (query) => (query.state.data?.items.some((row) => isActive(row.status)) ? 5000 : false),
  })
}

export function useBacktest(backtestId: number | null) {
  useJobProgress<Backtest>('backtest', backtestKeys.detail, backtestKeys.lists())
  return useQuery({
    queryKey: backtestKeys.detail(backtestId ?? 0),
    queryFn: (): Promise<BacktestDetail> => unwrap(api.GET('/api/v1/backtests/{backtest_id}', { params: { path: { backtest_id: backtestId as number } } })),
    enabled: backtestId !== null,
    refetchInterval: (query) => (query.state.data && isActive(query.state.data.status) ? 3000 : false),
  })
}

export type ArtifactPart = 'equity' | 'trades' | 'orders' | 'fills' | 'per_symbol' | 'monthly_returns' | 'series' | 'warnings' | 'logs'

/** Parts of a finished result. They never change, so they are cached for the session. */
export function useArtifacts(backtestId: number | null, parts: readonly ArtifactPart[], enabled = true) {
  return useQuery({
    queryKey: backtestKeys.detail(backtestId ?? 0, 'artifacts', parts.join(',')),
    queryFn: (): Promise<Artifacts> => unwrap(api.GET('/api/v1/backtests/{backtest_id}/artifacts', { params: { path: { backtest_id: backtestId as number }, query: { parts: parts.join(',') } } })),
    enabled: enabled && backtestId !== null,
    staleTime: Infinity,
  })
}

/** The most bars of one answer. A period with more of them comes in several answers, the latest bars first. */
const BARS_PER_ANSWER = 5000

async function allBars(symbol: string, start: string | null, end: string | null): Promise<Bars['bars']> {
  const { bars } = await unwrap(api.GET('/api/v1/market/bars', { params: { query: { symbol, timeframe: '1d', start: start ?? undefined, end: end ?? undefined } } }))
  const first = bars[0]
  if (!first || start === null || bars.length < BARS_PER_ANSWER || dayOf(first.t) <= start) return bars
  return [...(await allBars(symbol, start, dayOf(first.t - 86_400))), ...bars]
}

/** Daily bars of one symbol over the whole test window, for the price chart with trade markers. */
export function useSymbolBars(symbol: string | null, start: string | null, end: string | null, enabled = true) {
  return useQuery({
    queryKey: backtestKeys.scope('bars', symbol, start, end),
    queryFn: () => allBars(symbol as string, start, end),
    enabled: enabled && symbol !== null,
    staleTime: 10 * 60_000,
    retry: false,
  })
}

export interface CreateBacktestInput {
  strategy_id: number
  version?: number | null
  config: BacktestConfig
  name?: string
}

export function useBacktestMutations() {
  const queryClient = useQueryClient()
  const refresh = () => void queryClient.invalidateQueries({ queryKey: backtestKeys.lists() })
  const create = useMutation({
    mutationFn: (input: CreateBacktestInput): Promise<Backtest> => unwrap(api.POST('/api/v1/backtests', { body: { strategy_id: input.strategy_id, version: input.version ?? undefined, config: input.config, name: input.name ?? '' } })),
    onSuccess: (backtest) => {
      queryClient.setQueryData(backtestKeys.detail(backtest.id), backtest)
      refresh()
    },
  })
  const cancel = useMutation({
    mutationFn: (id: number): Promise<Backtest> => unwrap(api.POST('/api/v1/backtests/{backtest_id}/cancel', { params: { path: { backtest_id: id } } })),
    onSuccess: (backtest) => {
      queryClient.setQueryData(backtestKeys.detail(backtest.id), backtest)
      refresh()
    },
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/backtests/{backtest_id}', { params: { path: { backtest_id: id } } }))
    },
    onSuccess: (_data, id) => {
      queryClient.removeQueries({ queryKey: backtestKeys.detail(id) })
      refresh()
    },
  })
  return { create, cancel, remove }
}
