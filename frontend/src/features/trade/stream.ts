/**
 * Event-stream rules of the simulator: which queries an event makes stale. Registered once, when the route
 * modules are discovered. (What `account` and `world` events mean for the lists of accounts and worlds is
 * registered by the application providers.)
 */
import type { QueryClient } from '@tanstack/react-query'

import { accountKeys, competitionKeys, marketKeys, worldKeys } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import { tradeKeys } from './api'
import { LIVE_WORLD_ID } from './types'

let registered = false

/** These change with an order, a fill or a booking, which has an event of its own, and not with the clock. */
const WITHOUT_PRICES = ['orders', 'order', 'fills', 'ledger', 'trades']

/** The accounts at hand that may be in a world: only those known to be in another one are left out. */
function accountsIn(queryClient: QueryClient, worldId: number): number[] {
  const worldOf = new Map<number, number>()
  const ids = new Set<number>()
  for (const { queryKey, state } of queryClient.getQueryCache().findAll({ queryKey: accountKeys.all })) {
    const [, kind, accountId, part] = queryKey
    const known: unknown[] = kind === 'list' && Array.isArray(state.data) ? state.data : part === 'detail' && state.data ? [state.data] : []
    for (const account of known as { id: number; world_id: number }[]) worldOf.set(account.id, account.world_id)
    if (kind === 'of' && typeof accountId === 'number') ids.add(accountId)
  }
  return [...ids].filter((id) => (worldOf.get(id) ?? worldId) === worldId)
}

export function registerSimulatorStreamRules(): void {
  if (registered) return
  registered = true
  const listsLater = { queryKey: accountKeys.lists(), later: true }
  eventStream.invalidateOn('order', (event) => [tradeKeys.account(event.account_id), listsLater])
  eventStream.invalidateOn('fill', (event) => [tradeKeys.account(event.account_id), listsLater])
  // A replay world that moved has new prices and new valuations.
  eventStream.invalidateOn('world', (event, queryClient) =>
    event.world_id === LIVE_WORLD_ID
      ? []
      : [
          marketKeys.scope('world', event.world_id),
          listsLater,
          ...accountsIn(queryClient, event.world_id).map((accountId) => ({ queryKey: tradeKeys.account(accountId), except: WITHOUT_PRICES })),
        ],
  )
  // While a competition's clock plays its page asks at intervals; every stop and the end are followed at once.
  eventStream.invalidateOn('world', (event) => (event.world_id === LIVE_WORLD_ID || event.status === 'running' ? [] : [competitionKeys.all]))
  eventStream.invalidateOn('notification', (event) => (event.kind.startsWith('competition_') ? [competitionKeys.all, worldKeys.all, accountKeys.all] : []))
}
