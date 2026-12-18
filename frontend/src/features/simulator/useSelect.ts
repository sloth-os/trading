import { useCallback, useEffect, useState } from 'react'

import { useSelection } from '@/app/selection'

/**
 * Make a world (and optionally one of its accounts) the global selection. A world or account that was just
 * created is not in the selection's lists yet, and an unknown id would be discarded: the request is kept
 * until the lists have caught up.
 */
export function useSelect(): (worldId: number, accountId?: number | null) => void {
  const selection = useSelection()
  const [pending, setPending] = useState<{ worldId: number; accountId: number | null } | null>(null)

  useEffect(() => {
    if (!pending) return
    if (selection.worldId !== pending.worldId) {
      if (selection.worlds.some((world) => world.id === pending.worldId)) selection.setWorld(pending.worldId)
      return
    }
    if (pending.accountId === null || selection.accountId === pending.accountId) {
      setPending(null)
      return
    }
    if (selection.accounts.some((account) => account.id === pending.accountId)) selection.setAccount(pending.accountId)
  }, [pending, selection])

  return useCallback((worldId: number, accountId: number | null = null) => setPending({ worldId, accountId }), [])
}
