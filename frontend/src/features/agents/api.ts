/** Trading agents: configuration, lifecycle, runs with transcripts, and the journal. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { accountKeys, createKeys, pollWhile } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import { proposalKeys } from '../copilot/api'
import { providerKeys } from '../providers/api'

type Schemas = components['schemas']
export type Agent = Schemas['AgentOut']
export type AgentConfig = Schemas['AgentConfig']
export type AgentRun = Schemas['AgentRunOut']
export type AgentRunDetail = Schemas['AgentRunDetailOut']
export type AgentMemory = Schemas['AgentMemoryOut']
export type AgentStatus = Agent['status']
export type RunStatus = AgentRun['status']

export interface Paged<T> {
  items: T[]
  next_cursor?: string | null
}

export const agentKeys = createKeys('agents')

let registered = false

/**
 * A run that starts, advances or ends refreshes the agent, its runs and its journal. When the agent was started, stopped
 * or deleted elsewhere, also with its account, the automation of the account has changed.
 */
export function registerAgentStreamRules(): void {
  if (registered) return
  registered = true
  eventStream.invalidateOn('agent_run', (event) => [agentKeys.detail(event.agent_id), agentKeys.lists(), ...(event.status === 'running' ? [] : [proposalKeys.all, accountKeys.all])])
  eventStream.invalidateOn('account', (event) => (event.listed === false ? [] : [agentKeys.all]))
}

export function useAgents(params: { cursor?: string; limit?: number } = {}) {
  return useQuery({
    queryKey: agentKeys.list(params),
    queryFn: (): Promise<Paged<Agent>> => unwrap(api.GET('/api/v1/agents', { params: { query: { cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

export function useAgent(agentId: number | null) {
  return useQuery({
    queryKey: agentKeys.detail(agentId ?? 0),
    queryFn: (): Promise<Agent> => unwrap(api.GET('/api/v1/agents/{agent_id}', { params: { path: { agent_id: agentId as number } } })),
    enabled: agentId !== null,
    // A scheduled run can start while nobody watches the event stream.
    refetchInterval: pollWhile(30_000, (agent) => agent.status === 'active'),
  })
}

export function useAgentRuns(agentId: number | null, params: { cursor?: string; limit?: number } = {}) {
  return useQuery({
    queryKey: agentKeys.detail(agentId ?? 0, 'runs', params),
    queryFn: (): Promise<Paged<AgentRun>> => unwrap(api.GET('/api/v1/agents/{agent_id}/runs', { params: { path: { agent_id: agentId as number }, query: { cursor: params.cursor, limit: params.limit ?? 20 } } })),
    enabled: agentId !== null,
    placeholderData: keepPreviousData,
    refetchInterval: pollWhile(2000, (page) => page.items.some((run) => run.status === 'running')),
  })
}

export function useAgentRun(agentId: number | null, runId: number | null) {
  return useQuery({
    queryKey: agentKeys.detail(agentId ?? 0, 'run', runId ?? 0),
    queryFn: (): Promise<AgentRunDetail> => unwrap(api.GET('/api/v1/agents/{agent_id}/runs/{run_id}', { params: { path: { agent_id: agentId as number, run_id: runId as number } } })),
    enabled: agentId !== null && runId !== null,
    refetchInterval: pollWhile(2000, (run) => run.status === 'running'),
  })
}

export function useAgentMemories(agentId: number | null, params: { cursor?: string; limit?: number } = {}) {
  return useQuery({
    queryKey: agentKeys.detail(agentId ?? 0, 'memories', params),
    queryFn: (): Promise<Paged<AgentMemory>> => unwrap(api.GET('/api/v1/agents/{agent_id}/memories', { params: { path: { agent_id: agentId as number }, query: { cursor: params.cursor, limit: params.limit ?? 20 } } })),
    enabled: agentId !== null,
    placeholderData: keepPreviousData,
  })
}

export interface AgentInput {
  name: string
  account_id: number
  instructions: string
  provider_id: number | null
  model: string
  config: AgentConfig
}

export function useAgentMutations() {
  const queryClient = useQueryClient()
  const settle = (agent: Agent) => {
    queryClient.setQueryData(agentKeys.detail(agent.id), agent)
    void queryClient.invalidateQueries({ queryKey: agentKeys.lists() })
    // Starting or stopping an agent claims or releases its account's automation slot.
    void queryClient.invalidateQueries({ queryKey: accountKeys.all })
  }
  const create = useMutation({
    mutationFn: (input: AgentInput): Promise<Agent> => unwrap(api.POST('/api/v1/agents', { body: { name: input.name, account_id: input.account_id, instructions: input.instructions, provider_id: input.provider_id, model: input.model || null, config: input.config } })),
    onSuccess: settle,
  })
  const update = useMutation({
    mutationFn: ({ id, input }: { id: number; input: Omit<AgentInput, 'account_id'> }): Promise<Agent> =>
      unwrap(api.PATCH('/api/v1/agents/{agent_id}', { params: { path: { agent_id: id } }, body: { name: input.name, instructions: input.instructions, config: input.config, provider_id: input.provider_id, model: input.model, default_provider: input.provider_id === null } })),
    onSuccess: settle,
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/agents/{agent_id}', { params: { path: { agent_id: id } } }))
    },
    onSuccess: (_data, id) => {
      queryClient.removeQueries({ queryKey: agentKeys.detail(id) })
      void queryClient.invalidateQueries({ queryKey: agentKeys.lists() })
      void queryClient.invalidateQueries({ queryKey: accountKeys.all })
    },
  })
  const lifecycle = useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'start' | 'pause' | 'stop' }): Promise<Agent> => {
      const params = { params: { path: { agent_id: id } } }
      if (action === 'start') return unwrap(api.POST('/api/v1/agents/{agent_id}/start', params))
      if (action === 'pause') return unwrap(api.POST('/api/v1/agents/{agent_id}/pause', params))
      return unwrap(api.POST('/api/v1/agents/{agent_id}/stop', params))
    },
    onSuccess: settle,
  })
  /** `providerId` is the provider the page names: the server refuses the run when another one would answer by now. */
  const runNow = useMutation({
    mutationFn: ({ id, providerId }: { id: number; providerId: number }): Promise<AgentRun> => unwrap(api.POST('/api/v1/agents/{agent_id}/run', { params: { path: { agent_id: id } }, body: { expected_provider_id: providerId } })),
    onSuccess: (_run, { id }) => void queryClient.invalidateQueries({ queryKey: agentKeys.detail(id) }),
    onError: () => void queryClient.invalidateQueries({ queryKey: providerKeys.all }),
  })
  const deleteMemory = useMutation({
    mutationFn: async ({ id, memoryId }: { id: number; memoryId: number }): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/agents/{agent_id}/memories/{memory_id}', { params: { path: { agent_id: id, memory_id: memoryId } } }))
    },
    onSuccess: (_data, { id }) => void queryClient.invalidateQueries({ queryKey: agentKeys.detail(id, 'memories') }),
  })
  return { create, update, remove, lifecycle, runNow, deleteMemory }
}
