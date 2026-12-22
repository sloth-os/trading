/** Leads from the page of an account or a competition to trading with exactly that account. */
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router'

import { useSelection } from '@/app/selection'
import { Button } from '@/ui'

import { useSelect } from './useSelect'

/** Selects the account everywhere, then opens the trading page. */
export function TradeButton({ worldId, accountId }: { worldId: number; accountId: number }) {
  const selection = useSelection()
  const select = useSelect()
  const navigate = useNavigate()
  const [going, setGoing] = useState(false)
  const ready = selection.worldId === worldId && selection.accountId === accountId
  useEffect(() => {
    if (going && ready) void navigate('/trade')
  }, [going, ready, navigate])
  return (
    <Button
      variant="primary"
      loading={going}
      onClick={() => {
        setGoing(true)
        select(worldId, accountId)
      }}
    >
      Trade
    </Button>
  )
}
