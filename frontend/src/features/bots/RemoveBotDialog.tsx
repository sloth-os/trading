/** Confirmation for deleting a bot, with the choice of cancelling the orders it still has working. */
import { useEffect, useState } from 'react'

import { Checkbox, ConfirmDialog, ErrorState, useToast } from '@/ui'

import { useDeploymentMutations } from './api'
import type { Deployment } from './types'

export function RemoveBotDialog({ bot, onOpenChange, onRemoved }: { bot: Deployment | null; onOpenChange: (open: boolean) => void; onRemoved: () => void }) {
  const toast = useToast()
  const { remove } = useDeploymentMutations()
  const [cancelOrders, setCancelOrders] = useState(true)
  const reset = remove.reset
  useEffect(() => {
    if (bot) {
      setCancelOrders(true)
      reset()
    }
  }, [bot, reset])
  return (
    <ConfirmDialog
      open={bot !== null}
      onOpenChange={onOpenChange}
      title={`Delete ${bot?.name ?? 'the bot'}?`}
      description="The bot and its run log are removed. Positions it opened stay in the account; orders it already sent stay in the order history."
      confirmLabel="Delete bot"
      tone="danger"
      onConfirm={async () => {
        if (!bot) return
        try {
          await remove.mutateAsync({ id: bot.id, cancelOrders })
          toast.success('Bot deleted')
          onRemoved()
        } catch {
          // The error is shown in the dialog.
        }
      }}
    >
      <div className="flex flex-col gap-3">
        <Checkbox label="Also cancel the orders the bot still has working" checked={cancelOrders} onCheckedChange={setCancelOrders} />
        {remove.error ? <ErrorState compact error={remove.error} title="Could not delete the bot" /> : null}
      </div>
    </ConfirmDialog>
  )
}
