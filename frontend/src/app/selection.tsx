/**
 * The selected world and account: global context for every market read and every trade.
 *
 * Every tab has its own, so that a choice in one never moves an order that is being written in another; a new tab
 * begins with that of the tab used last. Only the ids are kept (per user); names and state always come from the server. An id
 * that the server no longer lists falls back to the live world and its first account, and whoever had it on the screen is
 * told. While no feature uses the selection, or the simulator routes are not available (`/worlds` answers 404), the
 * context reports `available: false` and the selectors are not shown.
 */
import { useQuery } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import type { AccountSummary, WorldSummary } from '@/lib/api/types'
import { useLocalSetting } from '@/lib/hooks/useLocalSetting'
import { accountList, worldList } from '@/lib/lists'
import { useSession } from '@/lib/session'
import { useToast } from '@/ui'

export interface SelectionValue {
  /** False while the simulator API is not there (or the user is signed out). */
  available: boolean
  /** The worlds or the accounts are on their way: "no account" is not known yet. */
  loading: boolean
  /** Why the worlds or the accounts are missing. Null while they are asked for, and while an earlier answer is there. */
  error: Error | null
  /** Ask again for the list that is missing. */
  retry: () => void
  worlds: readonly WorldSummary[]
  /** Accounts of the selected world. */
  accounts: readonly AccountSummary[]
  world: WorldSummary | null
  account: AccountSummary | null
  worldId: number | null
  accountId: number | null
  /** True when the selected world runs on simulated time. */
  isReplay: boolean
  /** How often what was selected in this tab has gone, so that something else took its place. What was being written for
   * it starts anew: the key of an order ticket. */
  replaced: number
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
  retry: () => {},
  worlds: [],
  accounts: [],
  world: null,
  account: null,
  worldId: null,
  accountId: null,
  isReplay: false,
  replaced: 0,
  setWorld: () => {},
  setAccount: () => {},
}

const SelectionContext = createContext<SelectionValue>(EMPTY)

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

interface Selected {
  world: WorldSummary | null
  account: AccountSummary | null
}

/** What to say when `before`, which this tab has shown, had to make way for `now`. */
function replacedNotice(before: Selected, now: Selected) {
  const sameWorld = now.world?.id === before.world?.id
  const gone = sameWorld ? `“${before.account?.name}” is no longer among your open accounts.` : `“${before.world?.name}” is no longer among your worlds.`
  const place = sameWorld ? '' : ` in “${now.world?.name}”`
  return {
    tone: 'warning' as const,
    title: now.account ? `Another ${sameWorld ? 'account' : 'world'} is selected` : 'No account is selected',
    description: `${gone} ${now.account ? `“${now.account.name}”${place} is selected now.` : `You have no ${sameWorld ? 'other account in this world' : `account${place}`}.`}`,
    // Whoever looks at this tab again hours later has to see it, too.
    duration: document.hasFocus() ? 9000 : Infinity,
  }
}

export function SelectionProvider({ children, enabled = true }: { children: ReactNode; enabled?: boolean }) {
  const { user } = useSession()
  const { toast, dismiss } = useToast()
  // Without a feature that uses the simulator nothing is requested (and nothing is logged as a failed request).
  const userId = enabled ? (user?.id ?? null) : null
  const storageUserId = user?.id ?? null
  const [stored, setStored] = useLocalSetting<StoredSelection>('selection', NONE, { userId: storageUserId, validate: isStored, perTab: true })

  const worldsQuery = useQuery({
    ...worldList(),
    enabled: userId !== null,
    staleTime: 30_000,
  })
  const hasWorlds = Array.isArray(worldsQuery.data)
  const accountsQuery = useQuery({
    ...accountList(),
    enabled: userId !== null && hasWorlds,
    staleTime: 30_000,
  })

  const worlds = worldsQuery.data ?? null
  const allAccounts = accountsQuery.data ?? null
  const resolved = useMemo(() => resolveSelection(stored, worlds ?? [], allAccounts ?? []), [stored, worlds, allAccounts])

  // Write the validated ids back, so that the id of something that is gone does not survive.
  const resolvedWorldId = resolved.world?.id ?? null
  const resolvedAccountId = resolved.account?.id ?? null
  const settled = worlds !== null && allAccounts !== null
  const [replaced, setReplaced] = useState(0)
  const shown = useRef<Selected & { userId: number | null }>(undefined)
  const notice = useRef<number>(undefined)
  const { world, account } = resolved
  /** Show the latest notice only, and none any more once the user has chosen. */
  const tell = useCallback(
    (next?: ReturnType<typeof replacedNotice>) => {
      if (notice.current !== undefined) dismiss(notice.current)
      notice.current = next && toast(next)
    },
    [toast, dismiss],
  )
  useEffect(() => {
    if (!settled) return
    const before = shown.current
    shown.current = { userId, world, account }
    if (stored.worldId === resolvedWorldId && stored.accountId === resolvedAccountId) return
    setStored({ worldId: resolvedWorldId, accountId: resolvedAccountId }, { chosen: false })
    const wasShown = before?.userId === userId && before.world?.id === stored.worldId && (before.account?.id ?? null) === stored.accountId
    // The first account of a world without one takes nothing away.
    if (!wasShown || (before.account === null && before.world?.id === resolvedWorldId)) return
    setReplaced((count) => count + 1)
    tell(replacedNotice(before, { world, account }))
  }, [settled, userId, stored.worldId, stored.accountId, resolvedWorldId, resolvedAccountId, world, account, setStored, tell])

  const choose = useCallback(
    (next: StoredSelection) => {
      tell()
      setStored(next)
    },
    [setStored, tell],
  )
  const setWorld = useCallback((worldId: number) => choose({ worldId, accountId: null }), [choose])
  const setAccount = useCallback((accountId: number) => choose({ worldId: resolvedWorldId, accountId }), [choose, resolvedWorldId])
  const { refetch: askForWorlds } = worldsQuery
  const { refetch: askForAccounts } = accountsQuery
  const retry = useCallback(() => void (hasWorlds ? askForAccounts() : askForWorlds()), [hasWorlds, askForAccounts, askForWorlds])
  const error = (worlds === null ? worldsQuery.error : null) ?? (allAccounts === null ? accountsQuery.error : null)

  const value = useMemo<SelectionValue>(
    () => ({
      available: userId !== null && worlds !== null,
      loading: userId !== null && (worldsQuery.isPending || (hasWorlds && accountsQuery.isPending)),
      error,
      retry,
      worlds: worlds ?? [],
      accounts: resolved.accounts,
      world: resolved.world,
      account: resolved.account,
      worldId: resolvedWorldId,
      accountId: resolvedAccountId,
      isReplay: resolved.world !== null && resolved.world.kind !== 'live',
      replaced,
      setWorld,
      setAccount,
    }),
    [userId, worlds, hasWorlds, worldsQuery.isPending, accountsQuery.isPending, error, retry, resolved, resolvedWorldId, resolvedAccountId, replaced, setWorld, setAccount],
  )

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
