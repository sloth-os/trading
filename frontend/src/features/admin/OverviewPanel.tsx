/** Server statistics at a glance: accounts of people, activity and shared model usage. */
import { Link } from 'react-router'

import { useMeta } from '@/app/meta'
import { counted, formatCompact, formatNumber } from '@/lib/format'
import { Card, ErrorState, KeyValueList, StatTile } from '@/ui'

import { useStats } from './api'

const count = (value: number | undefined) => (value === undefined ? '' : formatNumber(value, { decimals: 0 }))

export function OverviewPanel() {
  const stats = useStats()
  const meta = useMeta()
  if (stats.error && !stats.data) return <ErrorState error={stats.error} title="Could not load the server statistics" onRetry={() => void stats.refetch()} />
  const data = stats.data
  const loading = stats.isPending
  const jobs = Object.entries(data?.jobs ?? {}).sort(([a], [b]) => a.localeCompare(b))
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-3 page-lg:grid-cols-4">
        <StatTile label="Users" value={count(data?.users.total)} hint={data ? `${count(data.users.active)} active · ${counted(data.users.admins, 'administrator')} · ${count(data.users.disabled)} disabled` : undefined} loading={loading} />
        <StatTile label="Simulated accounts" value={count(data?.accounts)} hint={data ? `${counted(data.orders, 'order')} placed` : undefined} loading={loading} />
        <StatTile label="Jobs running now" value={count(data?.jobs_running_now)} hint={data ? `${counted(data.open_streams, 'open live stream')}` : undefined} loading={loading} />
        <StatTile
          label="Model requests, last 24 hours"
          value={count(data?.model_usage.requests_24h)}
          hint={data ? `${formatCompact(data.model_usage.input_tokens_24h)} tokens in · ${formatCompact(data.model_usage.output_tokens_24h)} out · ${counted(data.model_usage.requests_total, 'request')} in total` : undefined}
          loading={loading}
        />
      </div>
      <div className="grid gap-4 page-lg:grid-cols-2">
        <Card title="Jobs by status" description="Backtests, optimisations, analyses and agent runs since the server was installed." actions={<Link className="text-sm text-accent-text underline-offset-2 hover:underline" to="/admin/jobs">All jobs</Link>}>
          {jobs.length === 0 ? <p className="text-sm text-muted">{loading ? 'Loading…' : 'No job has run yet.'}</p> : <KeyValueList items={jobs.map(([status, total]) => ({ label: status.charAt(0).toUpperCase() + status.slice(1), value: count(total) }))} />}
        </Card>
        <Card title="This server">
          <KeyValueList
            items={[
              { label: 'Name', value: meta.data?.name ?? '' },
              { label: 'Version', value: meta.data?.version ?? '' },
              { label: 'Market data', value: meta.data ? (meta.data.data_mode === 'synthetic' ? 'Synthetic (generated prices)' : meta.data.data_mode) : '' },
              { label: 'Registration', value: meta.data ? { open: 'Open to everyone', invite: 'By invitation', closed: 'Closed' }[meta.data.registration_mode] : '' },
            ]}
          />
        </Card>
      </div>
    </div>
  )
}
