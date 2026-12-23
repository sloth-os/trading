/**
 * The user's worlds and accounts, as the header and many pages list them: one request for all of them.
 *
 * They are for names, states and rules. The clock of a world comes with the `world` events (`applyWorld`), and the
 * values of the accounts are asked for after every session only by the page that shows them (`useAccountValues`).
 */
import { queryOptions, type QueryClient } from '@tanstack/react-query'

import { http } from './api/client'
import { ApiError } from './api/errors'
import { itemsOf, type AccountSummary, type Page, type WorldSummary } from './api/types'
import { accountKeys, worldKeys } from './query'
import type { ServerEventMap } from './stream/eventStream'

/** A missing route (404) means "this server has no simulator yet", not an error to show. */
async function listOrNull<T>(path: string, query: Record<string, string | number | boolean>): Promise<T[] | null> {
  try {
    return itemsOf(await http.get<Page<T> | T[]>(path, { query }))
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) return null
    throw error
  }
}

export const worldList = <T extends WorldSummary = WorldSummary>() =>
  queryOptions({ queryKey: worldKeys.list(), queryFn: () => listOrNull<T>('/worlds', { limit: 200 }) })

export const accountList = <T extends AccountSummary = AccountSummary>(includeClosed = false) =>
  queryOptions({ queryKey: accountKeys.list({ includeClosed }), queryFn: () => listOrNull<T>('/accounts', { limit: 200, include_closed: includeClosed }) })

type Listed = Pick<WorldSummary, 'id'>

/**
 * Write what a `world` event says into the worlds at hand. Returns false when the server has to be asked all the same:
 * the world is new here, or an answer from before the event may still be on its way.
 */
export function applyWorld(queryClient: QueryClient, event: ServerEventMap['world']): boolean {
  const { world_id: id, ...changes } = event
  if (changes.now_ts === undefined) return false
  const move = <T extends Listed>(world: T): T => (world.id === id ? { ...world, ...changes } : world)
  let complete = true
  for (const queryKey of [worldKeys.list(), worldKeys.detail(id)]) {
    const query = queryClient.getQueryCache().find<Listed | Listed[] | null>({ queryKey, exact: true })
    if (!query) continue
    const { data, fetchStatus, isInvalidated, dataUpdatedAt: updatedAt } = query.state
    if (fetchStatus !== 'idle' || (isInvalidated && query.isActive()) || (Array.isArray(data) && !data.some((world) => world.id === id))) complete = false
    // The rest of the answer is as old as before, so it is asked for again when it would have been.
    else if (data && !isInvalidated) queryClient.setQueryData(queryKey, Array.isArray(data) ? data.map(move) : move(data), { updatedAt })
  }
  return complete
}
