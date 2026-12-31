/** What the shared model providers are used for by whom: the total of a period and one row per user. */

import { formatCompact, formatNumber } from '@/lib/format'
import { useKept } from '@/lib/kept'
import { Badge, Card, DataTable, EmptyState, SegmentedControl, StatTile, Time, useCursorPagination, type Column } from '@/ui'

import { AllowanceMeter } from '../providers/AllowanceMeter'
import { useSharedUsage, type SharedUsageRow } from './api'

type Period = '1' | '7' | '30' | '90'

const count = (value: number) => formatNumber(value, { decimals: 0 })

const COLUMNS: Column<SharedUsageRow>[] = [
  {
    id: 'user',
    header: 'User',
    cell: (row) => (
      <div className="min-w-0">
        <p className="flex flex-wrap items-center gap-1.5 font-medium">
          {row.username}
          {row.status === 'disabled' ? <Badge tone="warning">Disabled</Badge> : null}
        </p>
        {row.display_name && row.display_name !== row.username ? <p className="text-xs text-muted">{row.display_name}</p> : null}
      </div>
    ),
  },
  { id: 'requests', header: 'Requests', align: 'right', hideBelow: 'md', cell: (row) => count(row.requests) },
  { id: 'failed', header: 'Failed', align: 'right', hideBelow: 'md', cell: (row) => count(row.failed_requests) },
  { id: 'input', header: 'Input tokens', align: 'right', hideBelow: 'lg', cell: (row) => count(row.input_tokens) },
  { id: 'output', header: 'Output tokens', align: 'right', hideBelow: 'lg', cell: (row) => count(row.output_tokens) },
  { id: 'total', header: 'All tokens', align: 'right', cell: (row) => <span className="font-medium">{count(row.total_tokens)}</span> },
  {
    id: 'today',
    header: 'Today',
    cell: (row) =>
      row.daily_limit > 0 ? (
        <div className="flex min-w-28 flex-col gap-1">
          <span className="text-xs whitespace-nowrap">{`${formatCompact(row.tokens_today)} of ${formatCompact(row.daily_limit)}`}</span>
          <AllowanceMeter label={`Share of today’s allowance that ${row.username} has used`} used={row.tokens_today} limit={row.daily_limit} />
        </div>
      ) : (
        <div className="text-xs whitespace-nowrap">
          <p>{formatCompact(row.tokens_today)}</p>
          <p className="text-muted">{row.blocked ? 'Switched off' : 'No limit'}</p>
        </div>
      ),
  },
]

export function SharedUsagePanel() {
  const [period, setPeriod] = useKept<Period>('usage: period', '30')
  const pager = useCursorPagination('usage', 50)
  const usage = useSharedUsage({ days: Number(period), cursor: pager.cursor, limit: pager.limit })
  const totals = usage.data?.totals
  return (
    <Card
      title="Use of the shared providers"
      description="Requests and tokens per user, by calendar day (UTC). Users' own providers and what was asked or answered are not shown to anybody here."
      actions={
        <SegmentedControl<Period>
          aria-label="Period of the shared usage"
          size="sm"
          value={period}
          onValueChange={(value) => { setPeriod(value); pager.reset() }}
          options={[{ value: '1', label: 'Today' }, { value: '7', label: '7 days' }, { value: '30', label: '30 days' }, { value: '90', label: '90 days' }]}
        />
      }
      flush
    >
      {usage.error && !usage.data ? null : (
        <div className="grid gap-3 p-4 sm:grid-cols-2 page-lg:grid-cols-4">
          <StatTile label="Users" value={count(usage.data?.users ?? 0)} loading={usage.isPending} />
          <StatTile label="Requests" value={count(totals?.requests ?? 0)} hint={`${count(totals?.failed_requests ?? 0)} failed`} loading={usage.isPending} />
          <StatTile label="Tokens" value={formatCompact(totals?.total_tokens ?? 0)} hint={`${formatCompact(totals?.input_tokens ?? 0)} in · ${formatCompact(totals?.output_tokens ?? 0)} out`} loading={usage.isPending} />
          <StatTile label="Allowances start anew" value={usage.data ? <Time value={usage.data.resets_at} format="relative" /> : ''} hint="Every day at midnight UTC" loading={usage.isPending} />
        </div>
      )}
      <DataTable
        caption="Use of the shared providers by user"
        columns={COLUMNS}
        rows={usage.data?.items}
        rowKey={(row) => row.user_id}
        loading={usage.isPending}
        refreshing={usage.isFetching && usage.isPlaceholderData}
        error={usage.error}
        onRetry={() => void usage.refetch()}
        empty={<EmptyState compact title="Nobody used a shared provider in this period" />}
        pagination={pager.bind(usage.data, usage.isFetching)}
      />
    </Card>
  )
}
