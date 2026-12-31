/** The opt-in ranking of live accounts by time-weighted return. */

import { formatNumber, MIN_RATIO_RETURNS, MISSING_RATIO_REASON, shortHistoryReason } from '@/lib/format'
import { useKept } from '@/lib/kept'
import { Badge, Callout, Card, Change, DataTable, EmptyState, NotGiven, SegmentedControl, Time, type Column } from '@/ui'

import type { LeaderboardEntry, LeaderboardPeriod } from '../trade/types'
import { useLeaderboard } from './api'
import { SessionDate } from './SessionDate'

const PERIODS: { value: LeaderboardPeriod; label: string; title?: string }[] = [
  { value: '1m', label: '1 month' },
  { value: '3m', label: '3 months' },
  { value: 'ytd', label: 'Year to date' },
  { value: 'all', label: 'All', title: 'Since the record of an account began' },
]

export function LeaderboardPage() {
  const [period, setPeriod] = useKept<LeaderboardPeriod>('period', 'all')
  const board = useLeaderboard(period)
  const data = board.data
  const columns: Column<LeaderboardEntry>[] = [
    { id: 'rank', header: 'Rank', align: 'right', width: '4rem', cell: (row) => row.rank },
    {
      id: 'trader',
      header: 'Trader',
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium">{row.trader}</span>
          {row.is_mine ? <Badge tone="accent">You</Badge> : null}
        </span>
      ),
      narrow: (row) => (row.attempts > 1 ? `${row.attempts} attempts` : null),
    },
    { id: 'account', header: 'Account', hideBelow: 'md', cell: (row) => <span className="text-muted">{row.account_name}</span> },
    { id: 'return', header: 'Return', align: 'right', cell: (row) => <Change value={row.return_pct} kind="percent" />, narrow: (row) => <>Drawdown <Change value={row.max_drawdown} kind="percent" /></> },
    { id: 'drawdown', header: 'Maximum drawdown', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.max_drawdown} kind="percent" /> },
    { id: 'sharpe', header: 'Sharpe', align: 'right', hideBelow: 'md', cell: (row) => (row.sharpe === null ? <NotGiven reason={shortHistoryReason(row.sessions) ?? MISSING_RATIO_REASON} /> : formatNumber(row.sharpe, { decimals: 2 })) },
    { id: 'sessions', header: 'Sessions', align: 'right', hideBelow: 'lg', cell: (row) => row.sessions },
    { id: 'attempts', header: 'Attempts', align: 'right', hideBelow: 'md', cell: (row) => (row.attempts > 1 ? <Badge tone="warning">{row.attempts}</Badge> : row.attempts) },
    { id: 'since', header: 'Since', hideBelow: 'xl', nowrap: true, cell: (row) => <SessionDate value={row.since_ts} /> },
  ]
  return (
    <div className="flex flex-col gap-4">
      {data && data.pending_account_ids.length > 0 ? (
        <Callout tone="info" title="Your public account is not ranked yet">
          An account appears after {data.min_sessions} completed sessions of its record. The record begins when an account is opened in public or reset. If it was made public later, the record begins with the first close after that: one that finds at least $500 in the account and a newer price for each of its holdings.
        </Callout>
      ) : null}
      <Card
        flush
        title="Leaderboard"
        description="Live-world accounts whose owners opted in, ranked by time-weighted return. Simulated results; not a record of real trading."
        actions={<SegmentedControl aria-label="Period" size="sm" value={period} onValueChange={setPeriod} options={PERIODS} />}
        footer={data ? <span className="text-xs text-muted">Updated <Time value={data.generated_at} format="relative" />. Accounts need a record of at least {data.min_sessions} sessions, and {MIN_RATIO_RETURNS} in the period for a Sharpe ratio. “Attempts” counts every record that a trader has begun here, with all accounts: with many attempts, chance alone makes a good one.</span> : undefined}
      >
        <DataTable
          caption="Leaderboard"
          columns={columns}
          rows={data?.entries}
          rowKey={(row) => row.account_id}
          loading={board.isPending}
          refreshing={board.isFetching && !board.isPending}
          error={board.error ?? undefined}
          onRetry={() => void board.refetch()}
          empty={<EmptyState title="Nobody is ranked yet" description="To take part, turn on “Show on the public leaderboard” in the settings of a live-world account. Its record begins with the next close, and it is ranked 5 sessions later." />}
        />
      </Card>
    </div>
  )
}
