/** Trials: an agent repeated over one market. A trial is a job; its page and lists poll while it is at work. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { createKeys } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import type { Paged } from '../api'

type Schemas = components['schemas']
export type Trial = Schemas['AgentTrialOut']
export type TrialDetail = Schemas['AgentTrialDetailOut']
export type TrialPlan = Schemas['TrialPlanOut']
export type TrialInput = Schemas['TrialIn']
export type TrialStatus = Trial['status']
export type Spread = Schemas['SpreadOut']
export type Alternative = Schemas['AlternativeOut']
export type Repetition = Schemas['RepetitionOut']
export type RepetitionDetail = Schemas['RepetitionDetailOut']

export const trialKeys = createKeys('agent-trials')

export const isAtWork = (status: TrialStatus) => status === 'queued' || status === 'running'

let registered = false

/** The end of a trial shows at once; its progress is polled, because sessions finish faster than events are sent. */
export function registerTrialStreamRules(): void {
  if (registered) return
  registered = true
  eventStream.invalidateOn('job', (event) => (event.ref_type === 'agent_trial' && event.status !== 'running' ? [trialKeys.all] : []))
}

export interface TrialListParams {
  agentId?: number
  /** Only the other trials over the same market, days, rhythm and cash. */
  comparableTo?: number
  cursor?: string
  limit?: number
}

export function useTrials(params: TrialListParams = {}, enabled = true) {
  return useQuery({
    queryKey: trialKeys.list(params),
    queryFn: (): Promise<Paged<Trial>> => unwrap(api.GET('/api/v1/agent-trials', { params: { query: { agent_id: params.agentId, comparable_to_id: params.comparableTo, cursor: params.cursor, limit: params.limit ?? 20 } } })),
    enabled,
    placeholderData: keepPreviousData,
    refetchInterval: (query) => (query.state.data?.items.some((trial) => isAtWork(trial.status)) ? 3000 : false),
  })
}

export function useTrial(trialId: number | null) {
  return useQuery({
    queryKey: trialKeys.detail(trialId ?? 0),
    queryFn: (): Promise<TrialDetail> => unwrap(api.GET('/api/v1/agent-trials/{trial_id}', { params: { path: { trial_id: trialId as number } } })),
    enabled: trialId !== null,
    refetchInterval: (query) => (query.state.data && isAtWork(query.state.data.status) ? 1500 : false),
  })
}

/** A finished repetition does not change any more. */
export function useRepetition(trialId: number, number: number | null) {
  return useQuery({
    queryKey: trialKeys.detail(trialId, 'repetition', number),
    queryFn: (): Promise<RepetitionDetail> => unwrap(api.GET('/api/v1/agent-trials/{trial_id}/repetitions/{number}', { params: { path: { trial_id: trialId, number: number as number } } })),
    enabled: number !== null,
    staleTime: Infinity,
  })
}

/** What a trial would take. The answer to the last complete form stays while the next one is computed. */
export function useTrialPlan(agentId: number | null, input: TrialInput | null) {
  return useQuery({
    queryKey: trialKeys.scope('plan', agentId, input),
    queryFn: (): Promise<TrialPlan> => unwrap(api.POST('/api/v1/agents/{agent_id}/trials/plan', { params: { path: { agent_id: agentId as number } }, body: input as TrialInput })),
    enabled: agentId !== null && input !== null,
    placeholderData: keepPreviousData,
    // The allowance and the average of the runs change with every run.
    staleTime: 0,
    retry: false,
  })
}

export function useTrialMutations() {
  const queryClient = useQueryClient()
  const settle = (trial: TrialDetail) => {
    queryClient.setQueryData(trialKeys.detail(trial.id), trial)
    void queryClient.invalidateQueries({ queryKey: trialKeys.lists() })
  }
  const create = useMutation({
    mutationFn: ({ agentId, input }: { agentId: number; input: TrialInput }): Promise<TrialDetail> => unwrap(api.POST('/api/v1/agents/{agent_id}/trials', { params: { path: { agent_id: agentId } }, body: input })),
    onSuccess: settle,
    // Another provider than the one of the estimate may answer by now.
    onError: () => void queryClient.invalidateQueries({ queryKey: trialKeys.scope('plan') }),
  })
  const cancel = useMutation({
    mutationFn: (id: number): Promise<TrialDetail> => unwrap(api.POST('/api/v1/agent-trials/{trial_id}/cancel', { params: { path: { trial_id: id } } })),
    onSuccess: settle,
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/agent-trials/{trial_id}', { params: { path: { trial_id: id } } }))
    },
    onSuccess: (_data, id) => {
      // The page of the deleted trial may still be open: it must not ask for the trial, or for others like it, again.
      void queryClient.invalidateQueries({ queryKey: trialKeys.detail(id), refetchType: 'none' })
      void queryClient.invalidateQueries({ queryKey: trialKeys.lists(), predicate: ({ queryKey }) => (queryKey[2] as TrialListParams).comparableTo !== id })
    },
  })
  return { create, cancel, remove }
}
