/** Habits: measured facts about how the account trades. No score and no advice; only its owner sees them. */
import type { ReactNode } from 'react'

import { formatMoney, formatNumber, formatPercent } from '@/lib/format'
import { Card, ErrorState, KeyValueList, NotGiven, Skeleton } from '@/ui'

import { useHabits } from '../trade/api'
import type { Habits } from '../trade/types'
import { SessionDate } from './SessionDate'

const held = (value: number): string => (value < 1 ? `${formatNumber(value * 24, { decimals: 1 })} hours` : `${formatNumber(value, { decimals: 1 })} days`)

/** Why a figure is missing: `count` of `what` are there, `minimum` are needed. */
const tooFew = (habits: Habits, count: number, what: string): string => `Given from ${habits.minimum} ${what} on; there ${count === 1 ? 'is 1' : `are ${count}`} so far.`

function rows(habits: Habits, currency: string) {
  const { largest } = habits
  const enough = habits.closed >= habits.minimum
  const figure = (value: number | null, show: (value: number) => ReactNode, count = habits.closed, what = 'closed round trips') =>
    value === null ? <NotGiven reason={enough ? tooFew(habits, count, what) : tooFew(habits, habits.closed, 'closed round trips')} /> : show(value)
  return [
    {
      label: 'Largest position now',
      value: largest === null ? 'None' : `${largest.symbol}, ${formatMoney(largest.value, { currency })}${largest.share === null ? '' : ` (${formatPercent(largest.share, { decimals: 1 })} of equity)`}`,
    },
    { label: 'Closed round trips', value: `${habits.closed} (${habits.winners} with a gain, ${habits.losers} with a loss)` },
    { label: 'Open positions', value: `${habits.open_winners} at a gain, ${habits.open_losers} at a loss` },
    { label: 'Bought and sold', value: `${formatMoney(habits.traded_value, { currency })} in ${habits.executions} ${habits.executions === 1 ? 'fill' : 'fills'}` },
    { label: 'Turnover', hint: 'Bought and sold, as a multiple of the average equity.', value: figure(habits.turnover, (value) => `${formatNumber(value, { decimals: 1 })} times`) },
    { label: 'Commissions and slippage', value: formatMoney(habits.costs, { currency }) },
    { label: 'Costs relative to equity', hint: 'Of the average equity.', value: figure(habits.costs_pct, (value) => formatPercent(value)) },
    { label: 'Winners held for', hint: 'Half of them longer, half shorter.', value: habits.winners === 0 ? <NotGiven reason="No round trip has ended with a gain." /> : figure(habits.winners_held_days, held) },
    { label: 'Losers held for', hint: 'Half of them longer, half shorter.', value: habits.losers === 0 ? <NotGiven reason="No round trip has ended with a loss." /> : figure(habits.losers_held_days, held) },
    { label: 'Share of gains realized', hint: 'Winners that were closed, of all winners.', value: figure(habits.gains_realized, (value) => formatPercent(value, { decimals: 1 }), habits.winners + habits.open_winners, 'winners') },
    { label: 'Share of losses realized', hint: 'Losers that were closed, of all losers.', value: figure(habits.losses_realized, (value) => formatPercent(value, { decimals: 1 }), habits.losers + habits.open_losers, 'losers') },
  ]
}

export function HabitsCard({ accountId, currency, worldTime }: { accountId: number | null; currency: string; worldTime: boolean }) {
  const query = useHabits(accountId)
  const habits = query.data
  return (
    <Card title="Habits" description="Measured from your own fills. Only you see this.">
      {habits ? (
        <>
          <KeyValueList items={rows(habits, currency)} />
          {habits.closed < habits.minimum ? (
            <p className="mt-3 text-xs text-muted">
              Fewer than {habits.minimum} closed round trips say little about a habit, so only counts and sums are given.
            </p>
          ) : null}
          {!habits.complete && habits.since_ts !== null ? (
            <p className="mt-3 text-xs text-muted">
              Measured from the newest {formatNumber(habits.executions, { decimals: 0 })} fills, since <SessionDate value={habits.since_ts} world={worldTime} />.
            </p>
          ) : null}
        </>
      ) : query.error ? (
        <ErrorState error={query.error} title="Could not load the habits" onRetry={() => void query.refetch()} />
      ) : (
        <Skeleton className="h-48 w-full" />
      )}
    </Card>
  )
}
