/** Queries and mutations of bots: deployments of a strategy version on a paper account. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import { accountKeys, createKeys, pollWhile } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import type { Paged } from '../strategies/types'
import type { Deployment, DeploymentRun, DeploymentStatus } from './types'

export const deploymentKeys = createKeys('deployments')

let registered = false

/**
 * A bot evaluates when its world moves and its orders change the account: both events make the bot's status, last
 * signals and run log stale. When it was started, stopped or deleted elsewhere, also with its account, the automation of
 * the account has changed. Registered once, when the route module is loaded.
 */
export function registerBotStreamRules(): void {
  if (registered) return
  registered = true
  eventStream.invalidateOn('world', () => [deploymentKeys.all])
  eventStream.invalidateOn('order', () => [deploymentKeys.all])
  eventStream.invalidateOn('account', (event) => (event.listed === false ? [] : [deploymentKeys.all]))
}

export function useDeployments(params: { status?: DeploymentStatus; cursor?: string; limit?: number } = {}) {
  return useQuery({
    queryKey: deploymentKeys.list(params),
    queryFn: (): Promise<Paged<Deployment>> => unwrap(api.GET('/api/v1/deployments', { params: { query: { status: params.status, limit: params.limit ?? 25, cursor: params.cursor } } })),
    placeholderData: keepPreviousData,
  })
}

export function useDeployment(deploymentId: number | null) {
  return useQuery({
    queryKey: deploymentKeys.detail(deploymentId ?? 0),
    queryFn: (): Promise<Deployment> => unwrap(api.GET('/api/v1/deployments/{deployment_id}', { params: { path: { deployment_id: deploymentId as number } } })),
    enabled: deploymentId !== null,
    // The live world's bots run after the close without a world event reaching an idle tab.
    refetchInterval: pollWhile(30_000, (bot) => bot.status === 'active'),
  })
}

export function useDeploymentRuns(deploymentId: number | null, params: { cursor?: string; limit?: number } = {}) {
  return useQuery({
    queryKey: deploymentKeys.detail(deploymentId ?? 0, 'runs', params),
    queryFn: (): Promise<Paged<DeploymentRun>> => unwrap(api.GET('/api/v1/deployments/{deployment_id}/runs', { params: { path: { deployment_id: deploymentId as number }, query: { limit: params.limit ?? 25, cursor: params.cursor } } })),
    enabled: deploymentId !== null,
    placeholderData: keepPreviousData,
  })
}

export interface DeployInput {
  name: string
  strategy_id: number
  version?: number | null
  account_id: number
  symbols?: string[] | null
  params?: Record<string, number>
  active: boolean
}

export function useDeploymentMutations() {
  const queryClient = useQueryClient()
  const refresh = (id?: number) => {
    void queryClient.invalidateQueries({ queryKey: id === undefined ? deploymentKeys.all : deploymentKeys.lists() })
    if (id !== undefined) void queryClient.invalidateQueries({ queryKey: deploymentKeys.detail(id) })
    // The account's automation slot and its orders change with the bot.
    void queryClient.invalidateQueries({ queryKey: accountKeys.all })
  }
  const create = useMutation({
    mutationFn: (input: DeployInput): Promise<Deployment> =>
      unwrap(api.POST('/api/v1/deployments', { body: { name: input.name, strategy_id: input.strategy_id, version: input.version ?? undefined, account_id: input.account_id, symbols: input.symbols ?? undefined, params: input.params ?? {}, active: input.active } })),
    onSuccess: () => refresh(),
  })
  const update = useMutation({
    mutationFn: ({ id, status, cancelOrders = false, name }: { id: number; status?: 'active' | 'paused' | 'stopped'; cancelOrders?: boolean; name?: string }): Promise<Deployment> =>
      unwrap(api.PATCH('/api/v1/deployments/{deployment_id}', { params: { path: { deployment_id: id } }, body: { status, name, cancel_orders: cancelOrders } })),
    onSuccess: (deployment) => {
      queryClient.setQueryData(deploymentKeys.detail(deployment.id), deployment)
      refresh(deployment.id)
    },
  })
  const runNow = useMutation({
    mutationFn: (id: number): Promise<DeploymentRun> => unwrap(api.POST('/api/v1/deployments/{deployment_id}/run', { params: { path: { deployment_id: id } } })),
    onSuccess: (_run, id) => refresh(id),
  })
  const remove = useMutation({
    mutationFn: async ({ id, cancelOrders }: { id: number; cancelOrders: boolean }): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/deployments/{deployment_id}', { params: { path: { deployment_id: id }, query: { cancel_orders: cancelOrders } } }))
    },
    onSuccess: (_data, { id }) => {
      queryClient.removeQueries({ queryKey: deploymentKeys.detail(id) })
      refresh()
    },
  })
  return { create, update, runNow, remove }
}
