/**
 * Server state: one QueryClient and one query-key factory per resource.
 *
 * Convention: every resource has a factory made with `createKeys('<resource>')`. All of its keys start with
 * the resource name, so `queryClient.invalidateQueries({ queryKey: accountKeys.all })` refreshes everything
 * about that resource and the event stream can invalidate by prefix.
 *
 *   export const orderKeys = createKeys('orders')
 *   useQuery({ queryKey: orderKeys.list({ accountId, status }), queryFn: ... })
 *   useQuery({ queryKey: orderKeys.detail(orderId), queryFn: ... })
 */
import { MutationCache, QueryClient, type DefaultOptions, type QueryKey } from '@tanstack/react-query'

import { ApiError, isGone, isUnanswered } from './api/errors'

export interface ResourceKeys<Name extends string> {
  /** Prefix of every key of the resource. */
  all: readonly [Name]
  lists: () => readonly [Name, 'list']
  list: (params?: object) => readonly [Name, 'list', object]
  details: () => readonly [Name, 'detail']
  detail: (id: string | number, ...rest: readonly unknown[]) => readonly [Name, 'detail', string | number, ...unknown[]]
  /** Any other sub-resource: `keys.scope('equity', accountId, range)`. */
  scope: (...parts: readonly unknown[]) => readonly [Name, ...unknown[]]
}

export function createKeys<Name extends string>(name: Name): ResourceKeys<Name> {
  return {
    all: [name] as const,
    lists: () => [name, 'list'] as const,
    list: (params = {}) => [name, 'list', params] as const,
    details: () => [name, 'detail'] as const,
    detail: (id, ...rest) => [name, 'detail', id, ...rest] as const,
    scope: (...parts) => [name, ...parts] as const,
  }
}

/** Keys owned by the foundation slice. */
export const metaKeys = createKeys('meta')
export const authKeys = createKeys('auth')
export const notificationKeys = createKeys('notifications')
export const marketKeys = createKeys('market')
export const worldKeys = createKeys('worlds')
export const accountKeys = createKeys('accounts')
export const competitionKeys = createKeys('competitions')

/**
 * Placeholder data that keeps the previous page or range on screen while the next one loads, but only when
 * both belong to `scope` (a key prefix). Another account, world or symbol starts empty: its predecessor's
 * figures under a new name would be wrong, not just old.
 */
export function keepPreviousWithin(scope: QueryKey) {
  return <T>(previous: T | undefined, previousQuery: { queryKey: QueryKey } | undefined): T | undefined =>
    previousQuery !== undefined && scope.every((part, index) => previousQuery.queryKey[index] === part) ? previous : undefined
}

function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError) {
    // The request may have carried the cookie of a session that signing in again has replaced. If the session is
    // over, the provider drops the query before it is repeated.
    if (error.isUnauthenticated) return failureCount < 1
    // Other client errors will not change on retry; network and upstream failures may.
    if (error.status >= 400 && error.status < 500) return false
    return failureCount < 2
  }
  return failureCount < 1
}

/** For `refetchInterval`: ask again after `ms` as long as `waits` holds for the answer, but not for something that is gone. */
export function pollWhile<T>(ms: number, waits: (answer: T) => boolean) {
  return ({ state }: { state: { data: T | undefined; error: Error | null } }): number | false => (state.data !== undefined && !isGone(state.error) && waits(state.data) ? ms : false)
}

/** The failure of an action without an answer waits so long for what is read again, at most. */
const REREAD_MS = 3_000

/**
 * When an action got no answer, nobody knows whether it was carried out. When it was refused because its object is gone
 * (404) or in another state (409), the screen shows something else than there is. What is on it is then read again before
 * the failure is told, so that it appears together with the state of now and nothing is repeated before that. Every
 * mutation does it; the session, whose requests are none, asks for it.
 */
export async function readAgain(client: QueryClient, error: unknown): Promise<void> {
  const outdated = isUnanswered(error) || isGone(error) || (error instanceof ApiError && error.status === 409)
  if (outdated) await Promise.race([client.invalidateQueries(), new Promise((resolve) => setTimeout(resolve, REREAD_MS))])
}

const DEFAULTS: DefaultOptions = {
  queries: {
    networkMode: 'always', // the server may run on this computer
    staleTime: 15_000,
    gcTime: 5 * 60_000,
    retry: shouldRetry,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  },
  // By default the library keeps an action back, without a word, while the browser believes that there is no network, and
  // sends it when the network returns: an order would be placed hours later, at another price.
  mutations: { networkMode: 'always', retry: false },
}

export function createQueryClient(defaultOptions = DEFAULTS): QueryClient {
  const client: QueryClient = new QueryClient({
    defaultOptions,
    mutationCache: new MutationCache({
      onError: (error) => readAgain(client, error),
    }),
  })
  return client
}

export type { QueryKey }
