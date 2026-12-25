/** AI analyst: analysis jobs for a symbol and their results. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { createKeys } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import { providerKeys, usageKeys } from '../providers/api'

type Schemas = components['schemas']
export type Analysis = Schemas['AnalysisOut']
export type Outcome = Schemas['AnalysisOutcomeOut']
/** The page of one analysis also gets what the price did; the answer to a new request does not have it yet. */
export type AnalysisDetail = Analysis & { outcomes?: Outcome[] }
export type Scorecard = Schemas['ScorecardOut']
export type Job = Schemas['JobOut']
export type Horizon = 'swing' | 'position' | 'long_term'

export const HORIZONS: Record<Horizon, { label: string; meaning: string }> = {
  swing: { label: 'Swing', meaning: 'Days to a few weeks' },
  position: { label: 'Position', meaning: 'Weeks to a few months' },
  long_term: { label: 'Long term', meaning: 'Many months to years' },
}

export function horizonLabel(horizon: string): string {
  return HORIZONS[horizon as Horizon]?.label ?? horizon.replace(/_/g, ' ')
}

export const analysisKeys = createKeys('analyses')

let registered = false

/** An analysis is a job: its events refresh the report and the history. */
export function registerAnalystStreamRules(): void {
  if (registered) return
  registered = true
  eventStream.invalidateOn('job', (event) => (event.kind === 'analysis' ? [analysisKeys.all] : []))
}

export function isRunning(analysis: Pick<Analysis, 'status'> | undefined): boolean {
  return analysis?.status === 'queued' || analysis?.status === 'running'
}

export function useAnalyses(params: { symbol?: string; cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: analysisKeys.list(params),
    queryFn: (): Promise<{ items: Analysis[]; next_cursor?: string | null }> => unwrap(api.GET('/api/v1/ai/analyses', { params: { query: { symbol: params.symbol || undefined, cursor: params.cursor, limit: params.limit ?? 25 } } })),
    placeholderData: keepPreviousData,
    // The event stream reports progress; polling covers a stream that is reconnecting.
    refetchInterval: (query) => (query.state.data?.items.some((item) => isRunning(item)) ? 4000 : false),
  })
}

export function useAnalysis(analysisId: number | null) {
  return useQuery({
    queryKey: analysisKeys.detail(analysisId ?? 0),
    queryFn: (): Promise<AnalysisDetail> => unwrap(api.GET('/api/v1/ai/analyses/{analysis_id}', { params: { path: { analysis_id: analysisId as number } } })),
    enabled: analysisId !== null,
    refetchInterval: (query) => (isRunning(query.state.data) ? 2000 : false),
  })
}

export type FollowedSessions = 5 | 21 | 63
/** All worlds, one kind of them, or the id of one. */
export type WorldFilter = 'all' | 'live' | 'replay' | number

export interface ScorecardFilter {
  sessions: FollowedSessions
  /** Empty for all models. */
  model: string
  world: WorldFilter
}

export function useScorecard({ sessions, model, world }: ScorecardFilter) {
  return useQuery({
    queryKey: analysisKeys.scope('scorecard', { sessions, model, world }),
    queryFn: (): Promise<Scorecard> =>
      unwrap(api.GET('/api/v1/ai/analyses/scorecard', { params: { query: { sessions, model: model || undefined, ...(typeof world === 'number' ? { world_id: world } : { world }) } } })),
    placeholderData: keepPreviousData,
  })
}

/** Progress of the job behind a running analysis. */
export function useAnalysisJob(jobId: number | null, enabled: boolean) {
  return useQuery({
    queryKey: analysisKeys.scope('job', jobId ?? 0),
    queryFn: (): Promise<Job> => unwrap(api.GET('/api/v1/jobs/{job_id}', { params: { path: { job_id: jobId as number } } })),
    enabled: enabled && jobId !== null,
    refetchInterval: enabled ? 1500 : false,
  })
}

export interface AnalysisInput {
  symbol: string
  horizon: Horizon
  world_id: number
  provider_id: number | null
  model: string
}

export function useAnalysisMutations() {
  const queryClient = useQueryClient()
  const create = useMutation({
    mutationFn: (input: AnalysisInput): Promise<Analysis> => unwrap(api.POST('/api/v1/ai/analyses', { body: { symbol: input.symbol, horizon: input.horizon, world_id: input.world_id, provider_id: input.provider_id, model: input.model || null } })),
    onSuccess: (analysis) => {
      queryClient.setQueryData(analysisKeys.detail(analysis.id), analysis)
      void queryClient.invalidateQueries({ queryKey: analysisKeys.lists() })
      void queryClient.invalidateQueries({ queryKey: usageKeys.all })
    },
    // The provider that the page named may be disabled or gone by now.
    onError: () => void queryClient.invalidateQueries({ queryKey: providerKeys.all }),
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/ai/analyses/{analysis_id}', { params: { path: { analysis_id: id } } }))
    },
    onSuccess: (_data, id) => {
      queryClient.removeQueries({ queryKey: analysisKeys.detail(id) })
      void queryClient.invalidateQueries({ queryKey: analysisKeys.lists() })
    },
  })
  const cancel = useMutation({
    mutationFn: (jobId: number): Promise<Job> => unwrap(api.POST('/api/v1/jobs/{job_id}/cancel', { params: { path: { job_id: jobId } } })),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: analysisKeys.all }),
  })
  return { create, remove, cancel }
}
