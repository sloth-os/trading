/**
 * The selected world and account: global context for every market read and every trade.
 *
 * Only the ids are kept (per user, in local storage); names and state always come from the server, and a
 * stored id that the server no longer lists falls back to the live world and its first account. While no
 * feature uses the selection, or the simulator routes are not available (`/worlds` answers 404), the context
 * reports `available: false` and the selectors are not shown.
 */
import { useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

import { http } from '@/lib/api/client'
import { ApiError } from '@/lib/api/errors'
import { itemsOf, type AccountSummary, type Page, type WorldSummary } from '@/lib/api/types'
import { useLocalSetting } from '@/lib/hooks/useLocalSetting'
import { accountKeys, worldKeys } from '@/lib/query'
import { useSession } from '@/lib/session'

export interface SelectionValue {
  /** False while the simulator API is not there (or the user is signed out). */
  available: boolean
  loading: boolean
  error: ApiError | null
  worlds: readonly WorldSummary[]
  /** Accounts of the selected world. */
  accounts: readonly AccountSummary[]
  world: WorldSummary | null
  account: AccountSummary | null
  worldId: number | null
  accountId: number | null
  /** True when the selected world runs on simulated time. */
  isReplay: boolean
  setWorld: (worldId: number) => void
  setAccount: (accountId: number) => void
}

interface StoredSelection {
  worldId: number | null
  accountId: number | null
}

const NONE: StoredSelection = { worldId: null, accountId: null }

function isStored(value: unknown): value is StoredSelection {
  if (typeof value !== 'object' || value === null) return false
  const v = value as Record<string, unknown>
  const idOrNull = (x: unknown) => x === null || (typeof x === 'number' && Number.isInteger(x))
  return idOrNull(v.worldId) && idOrNull(v.accountId)
}

const EMPTY: SelectionValue = {
  available: false,
  loading: false,
  error: null,
  worlds: [],
  accounts: [],
  world: null,
  account: null,
  worldId: null,
  accountId: null,
  isReplay: false,
  setWorld: () => {},
  setAccount: () => {},
}

const SelectionContext = createContext<SelectionValue>(EMPTY)

/** A missing route (404) or a forbidden one means "this server has no simulator yet", not an error to show. */
async function listOrNull<T>(path: string): Promise<T[] | null> {
  try {
    return itemsOf(await http.get<Page<T> | T[]>(path, { query: { limit: 200 } }))
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) return null
    throw error
  }
}

/** Pick the valid selection for what the server lists. Exported for tests. */
export function resolveSelection(
  stored: StoredSelection,
  worlds: readonly WorldSummary[],
  accounts: readonly AccountSummary[],
): { world: WorldSummary | null; account: AccountSummary | null; accounts: AccountSummary[] } {
  const world = worlds.find((item) => item.id === stored.worldId) ?? worlds.find((item) => item.kind === 'live') ?? worlds[0] ?? null
  const inWorld = world ? accounts.filter((item) => item.world_id === world.id) : []
  const account = inWorld.find((item) => item.id === stored.accountId) ?? inWorld[0] ?? null
  return { world, account, accounts: inWorld }
}

export function SelectionProvider({ children, enabled = true }: { children: ReactNode; enabled?: boolean }) {
  const { user } = useSession()
  const queryClient = useQueryClient()
  // Without a feature that uses the simulator nothing is requested (and nothing is logged as a failed request).
  const userId = enabled ? (user?.id ?? null) : null
  const storageUserId = user?.id ?? null
  const [stored, setStored] = useLocalSetting<StoredSelection>('selection', NONE, { userId: storageUserId, validate: isStored })

  const worldsQuery = useQuery({
    queryKey: worldKeys.list(),
    queryFn: () => listOrNull<WorldSummary>('/worlds'),
    enabled: userId !== null,
    staleTime: 30_000,
    retry: false,
  })
  const hasWorlds = Array.isArray(worldsQuery.data)
  const accountsQuery = useQuery({
    queryKey: accountKeys.list(),
    queryFn: () => listOrNull<AccountSummary>('/accounts'),
    enabled: userId !== null && hasWorlds,
    staleTime: 30_000,
    retry: false,
  })

  const worlds = worldsQuery.data ?? null
  const allAccounts = accountsQuery.data ?? null
  const resolved = useMemo(() => resolveSelection(stored, worlds ?? [], allAccounts ?? []), [stored, worlds, allAccounts])

  // Write the validated ids back, so a stale id does not survive (for example after a world was deleted). An
  // id these lists do not hold may also be new (another tab created and selected it): the lists are read
  // again before it is replaced, because the setting is shared and the other tab would lose its selection.
  const resolvedWorldId = resolved.world?.id ?? null
  const resolvedAccountId = resolved.account?.id ?? null
  const settled = worlds !== null && allAccounts !== null
  const [looked, setLooked] = useState<StoredSelection>(NONE)
  useEffect(() => {
    if (!settled || (stored.worldId === resolvedWorldId && stored.accountId === resolvedAccountId)) return
    const unknown = (stored.worldId !== null && stored.worldId !== resolvedWorldId) || (stored.accountId !== null && stored.accountId !== resolvedAccountId)
    if (!unknown || (looked.worldId === stored.worldId && looked.accountId === stored.accountId)) {
      setStored({ worldId: resolvedWorldId, accountId: resolvedAccountId })
      return
    }
    let current = true
    const refetch = (queryKey: QueryKey) => queryClient.refetchQueries({ queryKey, exact: true }, { throwOnError: true })
    Promise.all([refetch(worldKeys.list()), refetch(accountKeys.list())]).then(
      () => current && setLooked({ worldId: stored.worldId, accountId: stored.accountId }),
      // Not confirmed: the shared setting stays as it is, this tab shows its fallback meanwhile.
      () => undefined,
    )
    return () => {
      current = false
    }
  }, [settled, stored.worldId, stored.accountId, resolvedWorldId, resolvedAccountId, looked, setStored, queryClient])

  const setWorld = useCallback((worldId: number) => setStored({ worldId, accountId: null }), [setStored])
  const setAccount = useCallback((accountId: number) => setStored({ worldId: resolvedWorldId, accountId }), [setStored, resolvedWorldId])

  const value = useMemo<SelectionValue>(() => {
    const failure = worldsQuery.error ?? accountsQuery.error
    return {
      available: userId !== null && worlds !== null,
      loading: userId !== null && (worldsQuery.isPending || (hasWorlds && accountsQuery.isPending)),
      error: failure instanceof ApiError ? failure : null,
      worlds: worlds ?? [],
      accounts: resolved.accounts,
      world: resolved.world,
      account: resolved.account,
      worldId: resolvedWorldId,
      accountId: resolvedAccountId,
      isReplay: resolved.world !== null && resolved.world.kind !== 'live',
      setWorld,
      setAccount,
    }
  }, [userId, worlds, hasWorlds, worldsQuery.isPending, worldsQuery.error, accountsQuery.isPending, accountsQuery.error, resolved, resolvedWorldId, resolvedAccountId, setWorld, setAccount])

  return <SelectionContext.Provider value={value}>{children}</SelectionContext.Provider>
}

/** The selected world and account. Outside the signed-in shell nothing is selected. */
export function useSelection(): SelectionValue {
  return useContext(SelectionContext)
}

/** Test helper: a fixed selection. */
export function StaticSelectionProvider({ value, children }: { value: Partial<SelectionValue>; children: ReactNode }) {
  return <SelectionContext.Provider value={{ ...EMPTY, ...value }}>{children}</SelectionContext.Provider>
}
