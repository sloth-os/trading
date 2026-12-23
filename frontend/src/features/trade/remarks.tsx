/**
 * Remarks in the order ticket: one fact about the account that bears on the order in the preview, with the user's own
 * figures. A remark never holds an order back, and one that was shown for a symbol does not come again on that day.
 */
import { useCallback, useEffect, useState } from 'react'

import { formatDecimal, formatMoney, formatPrice } from '@/lib/format'
import { usePreferences } from '@/lib/hooks'
import { useLocalSetting } from '@/lib/hooks/useLocalSetting'
import { useSession } from '@/lib/session'
import { Button, Callout, useToast } from '@/ui'

import type { OrderRemark } from './types'

interface ShownToday {
  day: string
  keys: string[]
}

const NOTHING: ShownToday = { day: '', keys: [] }

function isShownToday(value: unknown): value is ShownToday {
  if (typeof value !== 'object' || value === null) return false
  const { day, keys } = value as Record<string, unknown>
  return typeof day === 'string' && Array.isArray(keys) && keys.every((key) => typeof key === 'string')
}

/** The calendar day on the user's own clock, also in a replay world: it is the reader who has seen the remark. */
const today = (): string => new Date().toDateString()

/** Which remark to show for the order in the preview: the most relevant one that was not shown earlier today. */
export function useRemark(accountId: number | null, remarks: readonly OrderRemark[] | undefined): { shown: OrderRemark | null; nextOrder: () => void } {
  const { orderRemarks } = usePreferences()
  const { user } = useSession()
  const [stored, setStored] = useLocalSetting<ShownToday>('trade.remarks', NOTHING, { userId: user?.id, validate: isShownToday })
  // Those of the order that is being entered stay while its figures change.
  const [ofThisOrder, setOfThisOrder] = useState<readonly string[]>([])

  const keyOf = (remark: OrderRemark) => `${accountId}:${remark.kind}:${'symbol' in remark ? remark.symbol : ''}`
  const earlier = stored.day === today() ? stored.keys : []
  const shown = orderRemarks ? (remarks?.find((remark) => ofThisOrder.includes(keyOf(remark)) || !earlier.includes(keyOf(remark))) ?? null) : null
  const key = shown ? keyOf(shown) : null

  useEffect(() => {
    if (key === null) return
    setOfThisOrder((current) => (current.includes(key) ? current : [...current, key]))
    if (!earlier.includes(key)) setStored({ day: today(), keys: [...earlier, key] })
    // What was stored before only matters at the moment a remark appears.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  return { shown, nextOrder: useCallback(() => setOfThisOrder([]), []) }
}

const percent = (fraction: number): string => `${formatDecimal(fraction * 100, { minDecimals: 0, maxDecimals: 1 })}%`
const days = (count: number): string => (count === 0 ? 'less than a day' : count === 1 ? '1 day' : `${count} days`)

export function remarkText(remark: OrderRemark, currency: string): string {
  switch (remark.kind) {
    case 'concentration':
      return `With this order ${remark.symbol} would make up ${percent(remark.share)} of your account, orders that still wait included. If its price then moved by 10% against you, the account would lose ${percent(remark.share / 10)}.`
    case 'losing_position':
      return `Your position in ${remark.symbol} stands at a loss of ${percent(remark.loss)}: average cost ${formatPrice(remark.avg_cost, { currency })}, now ${formatPrice(remark.price, { currency })}. This order makes it larger.`
    case 'winner_sold':
      return `This order realizes a gain of ${percent(remark.gain)} on ${remark.symbol}, held for ${days(remark.held_days)}. You have held ${remark.loser_symbol}, at a loss of ${percent(remark.loser_loss)}, for ${days(remark.loser_held_days)}.`
    case 'many_round_trips': {
      const least = remark.at_least ? 'at least ' : ''
      return `You have bought and sold again ${least}${remark.round_trips} times in the last ${remark.sessions} sessions. Commissions and slippage came to ${least}${formatMoney(remark.costs, { currency })}, ${percent(remark.costs_pct)} of your account.`
    }
  }
}

export function RemarkNote({ remark, currency }: { remark: OrderRemark; currency: string }) {
  const { setOrderRemarks } = usePreferences()
  const toast = useToast()
  const [saving, setSaving] = useState(false)
  const switchOff = async () => {
    setSaving(true)
    try {
      await setOrderRemarks(false)
      toast.toast({ title: 'Remarks are off', description: 'You can turn them on again in the settings, under Appearance.', tone: 'info' })
    } catch (error) {
      setSaving(false)
      toast.error('Could not save the preference', error)
    }
  }
  return (
    <Callout tone="info" silent>
      <p>{remarkText(remark, currency)}</p>
      <Button size="sm" variant="ghost" className="mt-1 -ml-2" loading={saving} onClick={() => void switchOff()}>
        Do not show such remarks
      </Button>
    </Callout>
  )
}
