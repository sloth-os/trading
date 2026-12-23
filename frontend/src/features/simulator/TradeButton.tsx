/** Leads from the page of an account or a competition to trading with exactly that account. */
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router'

import { useSelection } from '@/app/selection'
import { accountList, worldList } from '@/lib/lists'
import { Button, useToast } from '@/ui'

import { useSelect } from './useSelect'

/** Selects the account everywhere, then opens the trading page. */
export function TradeButton({ worldId, accountId }: { worldId: number; accountId: number }) {
  const selection = useSelection()
  const select = useSelect()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const toast = useToast()
  const [going, setGoing] = useState(false)
  const ready = selection.worldId === worldId && selection.accountId === accountId
  useEffect(() => {
    if (going && ready) void navigate('/trade')
  }, [going, ready, navigate])

  /** Whether the lists behind the selection hold both, so that the selection can change to them. */
  const listed = () => {
    const holds = (queryKey: readonly unknown[], id: number) => queryClient.getQueryData<{ id: number }[] | null>(queryKey)?.some((item) => item.id === id) ?? false
    return holds(worldList().queryKey, worldId) && holds(accountList().queryKey, accountId)
  }
  const open = async () => {
    setGoing(true)
    if (!ready && !listed()) {
      // Joined or created in another window since the lists were read.
      await Promise.all([worldList().queryKey, accountList().queryKey].map((queryKey) => queryClient.refetchQueries({ queryKey, exact: true })))
      if (!listed()) {
        setGoing(false)
        toast.toast({ tone: 'danger', title: 'Could not open the account for trading', description: 'The server does not list it at the moment. Try again, or select it at the top of the page.' })
        return
      }
    }
    select(worldId, accountId)
  }
  return (
    <Button variant="primary" loading={going} onClick={() => void open()}>
      Trade
    </Button>
  )
}
