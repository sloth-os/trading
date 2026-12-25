/** Queries and mutations of optimizations (parameter searches). They are jobs, like backtests. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import { createKeys } from '@/lib/query'

import { useJobProgress } from '../backtests/api'
import { isActive, type RunStatus } from '../backtests/types'
import { strategyKeys } from '../strategies/api'
import type { Paged, SavedStrategy } from '../strategies/types'
import type { Optimization, OptimizationConfig, OptimizationDetail, OptimizationPlan } from './types'

export const optimizationKeys = createKeys('optimizations')

export function useOptimizations(params: { status?: RunStatus; cursor?: string; limit?: number } = {}) {
  useJobProgress<Optimization>('optimization', optimizationKeys.detail, optimizationKeys.lists())
  return useQuery({
    queryKey: optimizationKeys.list(params),
    queryFn: (): Promise<Paged<Optimization>> => unwrap(api.GET('/api/v1/optimizations', { params: { query: { status: params.status, limit: params.limit ?? 25, cursor: params.cursor } } })),
    placeholderData: keepPreviousData,
    refetchInterval: (query) => (query.state.data?.items.some((row) => isActive(row.status)) ? 5000 : false),
  })
}

export function useOptimization(optimizationId: number | null) {
  useJobProgress<OptimizationDetail>('optimization', optimizationKeys.detail, optimizationKeys.lists())
  return useQuery({
    queryKey: optimizationKeys.detail(optimizationId ?? 0),
    queryFn: (): Promise<OptimizationDetail> => unwrap(api.GET('/api/v1/optimizations/{optimization_id}', { params: { path: { optimization_id: optimizationId as number } } })),
    enabled: optimizationId !== null,
    refetchInterval: (query) => (query.state.data && isActive(query.state.data.status) ? 3000 : false),
  })
}

export interface SearchRequest {
  strategy_id: number
  version?: number | null
  config: OptimizationConfig
  name?: string
}

const requestBody = (input: SearchRequest) => ({ strategy_id: input.strategy_id, version: input.version ?? undefined, config: input.config, name: input.name ?? '' })

/** Windows and backtests of a walk-forward request, counted by the server; `null` asks for nothing. */
export function useWalkForwardPlan(request: SearchRequest | null) {
  return useQuery({
    queryKey: optimizationKeys.scope('plan', request),
    queryFn: ({ signal }): Promise<OptimizationPlan> => unwrap(api.POST('/api/v1/optimizations/plan', { body: requestBody(request as SearchRequest), signal })),
    enabled: request !== null,
    placeholderData: request === null ? undefined : keepPreviousData,
    staleTime: 60_000,
    retry: false,
  })
}

/** What the job of a running optimization is doing ("Searching in window 3 of 8."). */
export function useJobMessage(jobId: number | null) {
  return useQuery({
    queryKey: optimizationKeys.scope('job', jobId),
    queryFn: async (): Promise<string> => (await unwrap(api.GET('/api/v1/jobs/{job_id}', { params: { path: { job_id: jobId as number } } }))).message,
    enabled: jobId !== null,
    refetchInterval: 1500,
  })
}

export interface ApplyInput {
  id: number
  /** Position in the trial table (0 = best); omit to apply explicit `params`. */
  rank?: number
  params?: Record<string, number>
  note?: string
  /** The rules that get the values: those that were searched, or those of the strategy's current version. */
  base: 'searched' | 'current'
}

export function useOptimizationMutations() {
  const queryClient = useQueryClient()
  const refresh = () => void queryClient.invalidateQueries({ queryKey: optimizationKeys.lists() })
  const create = useMutation({
    mutationFn: (input: SearchRequest): Promise<Optimization> => unwrap(api.POST('/api/v1/optimizations', { body: requestBody(input) })),
    onSuccess: refresh,
  })
  const cancel = useMutation({
    mutationFn: (id: number): Promise<Optimization> => unwrap(api.POST('/api/v1/optimizations/{optimization_id}/cancel', { params: { path: { optimization_id: id } } })),
    onSuccess: (row) => {
      void queryClient.invalidateQueries({ queryKey: optimizationKeys.detail(row.id) })
      refresh()
    },
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/optimizations/{optimization_id}', { params: { path: { optimization_id: id } } }))
    },
    onSuccess: (_data, id) => {
      queryClient.removeQueries({ queryKey: optimizationKeys.detail(id) })
      refresh()
    },
  })
  /** Writes a parameter set back as a new version of the strategy (or a new strategy when it has none). */
  const apply = useMutation({
    mutationFn: (input: ApplyInput): Promise<SavedStrategy> =>
      unwrap(api.POST('/api/v1/optimizations/{optimization_id}/apply', { params: { path: { optimization_id: input.id } }, body: { rank: input.params ? undefined : input.rank, params: input.params, note: input.note ?? '', base: input.base } })),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: strategyKeys.all }),
  })
  return { create, cancel, remove, apply }
}
