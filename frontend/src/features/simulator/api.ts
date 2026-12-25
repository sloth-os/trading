/** Worlds, accounts (management) and the leaderboard. */
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'

import { api, unwrap } from '@/lib/api/client'
import { accountList, worldList } from '@/lib/lists'
import { accountKeys, competitionKeys, createKeys, marketKeys, worldKeys } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import { invalidateAccount } from '../trade/api'
import { isUnanswered } from '../trade/unanswered'
import { LIVE_WORLD_ID, type Account, type AccountCreate, type AccountDetail, type AccountUpdate, type Leaderboard, type LeaderboardPeriod, type Scenario, type StepResult, type World, type WorldCreate } from '../trade/types'

/** What the clock controls change in a world. */
const MOVES = ['now_ts', 'status', 'phase', 'speed'] as const satisfies readonly (keyof World)[]

export const leaderboardKeys = createKeys('leaderboard')

/**
 * For the `onError` of a mutation: what got no answer may have been carried out. `reread` is awaited, so that the failure
 * appears together with the state of now.
 */
export const whenUnanswered = (reread: () => unknown) => (error: unknown) => (isUnanswered(error) ? reread() : undefined)

/* ---- Worlds ---- */

/** `pollEvery`: when to ask again, for a reader whom the events of this world do not reach. */
export function useWorld(worldId: number | null, pollEvery?: (world: World | undefined) => number | false) {
  return useQuery({
    queryKey: worldKeys.detail(worldId ?? 0),
    queryFn: (): Promise<World> => unwrap(api.GET('/api/v1/worlds/{world_id}', { params: { path: { world_id: worldId as number } } })),
    enabled: worldId !== null,
    refetchInterval: pollEvery && ((query) => pollEvery(query.state.data)),
  })
}

const orEmpty = <T>(items: T[] | null): T[] => items ?? []

export function useWorlds() {
  return useQuery({
    ...worldList<World>(),
    select: orEmpty,
  })
}

export function useScenarios(enabled = true) {
  return useQuery({
    queryKey: worldKeys.scope('scenarios'),
    queryFn: (): Promise<Scenario[]> => unwrap(api.GET('/api/v1/worlds/scenarios')),
    staleTime: Infinity,
    enabled,
  })
}

/** After the clock moved: the world itself, its prices and every valuation in it. */
function worldMoved(queryClient: QueryClient, world: World): void {
  // The event of the last session is usually here before the answer, and has refreshed all of this already.
  const known = queryClient.getQueryData<World>(worldKeys.detail(world.id))
  if (eventStream.status === 'open' && known && MOVES.every((field) => known[field] === world[field])) return
  queryClient.setQueryData(worldKeys.detail(world.id), world)
  void queryClient.invalidateQueries({ queryKey: worldKeys.all })
  void queryClient.invalidateQueries({ queryKey: marketKeys.scope('world', world.id) })
  void queryClient.invalidateQueries({ queryKey: accountKeys.all })
  if (world.competition_id !== null) void queryClient.invalidateQueries({ queryKey: competitionKeys.all })
}

export function useCreateWorld() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: WorldCreate): Promise<World> => unwrap(api.POST('/api/v1/worlds', { body })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: worldKeys.all }),
    onError: whenUnanswered(() => queryClient.invalidateQueries({ queryKey: worldKeys.all })),
  })
}

export function useDeleteWorld() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (worldId: number) => unwrap(api.DELETE('/api/v1/worlds/{world_id}', { params: { path: { world_id: worldId } } })),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: worldKeys.all })
      void queryClient.invalidateQueries({ queryKey: accountKeys.all })
    },
  })
}

export function useUpdateWorld() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ worldId, body }: { worldId: number; body: { name?: string; speed?: number } }): Promise<World> =>
      unwrap(api.PATCH('/api/v1/worlds/{world_id}', { params: { path: { world_id: worldId } }, body })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: worldKeys.all }),
  })
}

/** The four clock controls of a replay world. */
export function useWorldClock(worldId: number | null) {
  const queryClient = useQueryClient()
  const params = { path: { world_id: worldId as number } }
  const onError = whenUnanswered(() => queryClient.invalidateQueries({ queryKey: worldKeys.all }))
  const step = useMutation({
    mutationFn: (steps: number): Promise<StepResult> => unwrap(api.POST('/api/v1/worlds/{world_id}/step', { params, body: { steps } })),
    onSuccess: (result) => worldMoved(queryClient, result.world),
    onError,
  })
  const play = useMutation({
    mutationFn: (speed: number | null): Promise<World> => unwrap(api.POST('/api/v1/worlds/{world_id}/play', { params, body: { speed } })),
    onSuccess: (world) => worldMoved(queryClient, world),
    onError,
  })
  const pause = useMutation({
    mutationFn: (): Promise<World> => unwrap(api.POST('/api/v1/worlds/{world_id}/pause', { params })),
    onSuccess: (world) => worldMoved(queryClient, world),
    onError,
  })
  const runTo = useMutation({
    mutationFn: (date: string): Promise<World> => unwrap(api.POST('/api/v1/worlds/{world_id}/run-to', { params, body: { date } })),
    onSuccess: (world) => worldMoved(queryClient, world),
    onError,
  })
  return { step, play, pause, runTo }
}

/* ---- Accounts ---- */

export function useAccounts(includeClosed = false) {
  return useQuery({
    ...accountList<Account>(includeClosed),
    select: orEmpty,
  })
}

/** The accounts with values that are on screen: they are asked for again whenever a value may have changed. */
export function useAccountValues(includeClosed: boolean) {
  useEffect(() => {
    const stale = () => [accountKeys.lists()]
    const off = [
      eventStream.invalidateOn('account', stale),
      eventStream.invalidateOn('order', stale),
      eventStream.invalidateOn('fill', stale),
      eventStream.invalidateOn('world', (event) => (event.world_id === LIVE_WORLD_ID ? [] : stale())),
      eventStream.invalidateOn('quote', () => [{ queryKey: accountKeys.lists(), later: document.hidden }]),
    ]
    return () => off.forEach((remove) => remove())
  }, [])
  return useAccounts(includeClosed)
}

export function useAccountMutations() {
  const queryClient = useQueryClient()
  const refresh = (account?: AccountDetail) => {
    if (account) invalidateAccount(queryClient, account.id)
    void queryClient.invalidateQueries({ queryKey: accountKeys.lists() })
  }
  const onError = whenUnanswered(() => queryClient.invalidateQueries({ queryKey: accountKeys.lists() }))
  const create = useMutation({
    mutationFn: (body: AccountCreate): Promise<AccountDetail> => unwrap(api.POST('/api/v1/accounts', { body })),
    onSuccess: refresh,
    onError,
  })
  const update = useMutation({
    mutationFn: ({ accountId, body }: { accountId: number; body: AccountUpdate }): Promise<AccountDetail> =>
      unwrap(api.PATCH('/api/v1/accounts/{account_id}', { params: { path: { account_id: accountId } }, body })),
    onSuccess: refresh,
  })
  const reset = useMutation({
    mutationFn: ({ accountId, startingCash }: { accountId: number; startingCash: string | null }): Promise<AccountDetail> =>
      unwrap(api.POST('/api/v1/accounts/{account_id}/reset', { params: { path: { account_id: accountId } }, body: { starting_cash: startingCash } })),
    onSuccess: refresh,
    onError,
  })
  const cash = useMutation({
    mutationFn: ({ accountId, action, amount, memo }: { accountId: number; action: 'deposit' | 'withdraw'; amount: string; memo: string }): Promise<AccountDetail> =>
      unwrap(api.POST('/api/v1/accounts/{account_id}/cash', { params: { path: { account_id: accountId } }, body: { action, amount, memo } })),
    onSuccess: refresh,
    onError,
  })
  const close = useMutation({
    mutationFn: (accountId: number): Promise<AccountDetail> => unwrap(api.DELETE('/api/v1/accounts/{account_id}', { params: { path: { account_id: accountId } } })),
    onSuccess: refresh,
  })
  return { create, update, reset, cash, close }
}

/* ---- Leaderboard ---- */

export function useLeaderboard(period: LeaderboardPeriod) {
  return useQuery({
    queryKey: leaderboardKeys.list({ period }),
    queryFn: (): Promise<Leaderboard> => unwrap(api.GET('/api/v1/leaderboard', { params: { query: { period, limit: 100 } } })),
    staleTime: 60_000,
  })
}
