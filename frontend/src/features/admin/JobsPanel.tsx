/** Every user's background jobs: status, progress, timing and the error of the failed ones. */

import { formatDuration } from '@/lib/format'
import { Badge, Card, DataTable, EmptyState, Input, Select, Time, useCursorPagination, type Column, type Tone } from '@/ui'
import { useDebounce } from '@/lib/hooks'
import { useKept } from '@/lib/kept'

import { useAdminJobs, type AdminJob, type JobStatus } from './api'
import { UserName } from './UserName'

const STATUS_OPTIONS = [
  { value: 'all', label: 'All statuses' },
  { value: 'queued', label: 'Queued' },
  { value: 'running', label: 'Running' },
  { value: 'done', label: 'Done' },
  { value: 'failed', label: 'Failed' },
  { value: 'canceled', label: 'Canceled' },
] as const

const STATUS: Record<JobStatus, { tone: Tone; label: string }> = {
  queued: { tone: 'neutral', label: 'Queued' },
  running: { tone: 'info', label: 'Running' },
  done: { tone: 'success', label: 'Done' },
  failed: { tone: 'danger', label: 'Failed' },
  canceled: { tone: 'warning', label: 'Canceled' },
}

export function jobDuration(job: Pick<AdminJob, 'started_at' | 'finished_at'>, now: number = Date.now()): number | null {
  if (!job.started_at) return null
  const start = Date.parse(job.started_at)
  const end = job.finished_at ? Date.parse(job.finished_at) : now
  return Number.isNaN(start) || Number.isNaN(end) ? null : Math.max(0, end - start)
}

const owner = (job: AdminJob) => (job.user_id === null ? <span className="text-muted">System</span> : <UserName id={job.user_id} name={job.username} />)

export function JobsPanel() {
  const [status, setStatus] = useKept<(typeof STATUS_OPTIONS)[number]['value']>('jobs: status', 'all')
  const [kindText, setKindText] = useKept('jobs: kind', '')
  const kind = useDebounce(kindText.trim(), 300)
  const pager = useCursorPagination('jobs', 50)
  const jobs = useAdminJobs({ status: status === 'all' ? '' : status, kind, cursor: pager.cursor, limit: pager.limit })

  const columns: Column<AdminJob>[] = [
    { id: 'id', header: 'Job', nowrap: true, cell: (row) => <span className="font-mono text-xs">#{row.id}</span> },
    {
      id: 'kind',
      header: 'Kind',
      cell: (row) => (
        <div className="min-w-0">
          <p className="font-medium">{row.kind}</p>
          {row.ref_type ? (
            <p className="text-xs text-muted">
              {row.ref_type}
              {row.ref_id !== null ? ` ${row.ref_id}` : ''}
            </p>
          ) : null}
        </div>
      ),
      narrow: owner,
    },
    { id: 'user', header: 'User', hideBelow: 'md', cell: owner },
    {
      id: 'status',
      header: 'Status',
      cell: (row) => (
        <div className="flex min-w-0 flex-col items-start gap-0.5">
          <Badge tone={STATUS[row.status].tone}>
            {STATUS[row.status].label}
            {row.status === 'running' ? ` ${Math.round(row.progress * 100)}%` : ''}
          </Badge>
          {row.cancel_requested && row.status === 'running' ? <span className="text-xs text-muted">Stopping…</span> : null}
          {row.error ? <span className="max-w-80 text-xs text-danger">{row.error}</span> : row.message && row.status !== 'done' ? <span className="max-w-80 text-xs text-muted">{row.message}</span> : null}
        </div>
      ),
    },
    { id: 'created', header: 'Created', nowrap: true, cell: (row) => <Time value={row.created_at} format="relative" /> },
    {
      id: 'duration',
      header: 'Duration',
      align: 'right',
      nowrap: true,
      hideBelow: 'md',
      cell: (row) => {
        const ms = jobDuration(row)
        return ms === null ? <span className="text-muted">Not started</span> : formatDuration(ms)
      },
    },
    { id: 'attempts', header: 'Attempts', align: 'right', hideBelow: 'lg', cell: (row) => row.attempts },
  ]

  return (
    <Card
      title="Jobs"
      description="Backtests, optimizations, analyses and agent trials of all users. The list refreshes while something is queued or running."
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-40">
            <Input aria-label="Filter by kind" placeholder="Kind, e.g. backtest" controlSize="sm" value={kindText} onChange={(event) => { setKindText(event.target.value); pager.reset() }} />
          </div>
          <div className="w-36">
            <Select aria-label="Filter by status" controlSize="sm" options={STATUS_OPTIONS} value={status} onValueChange={(value) => { setStatus(value); pager.reset() }} />
          </div>
        </div>
      }
      flush
    >
      <DataTable
        caption="Background jobs"
        columns={columns}
        rows={jobs.data?.items}
        rowKey={(row) => row.id}
        loading={jobs.isPending}
        refreshing={jobs.isFetching && jobs.isPlaceholderData}
        error={jobs.error}
        onRetry={() => void jobs.refetch()}
        empty={<EmptyState compact title={status !== 'all' || kind ? 'No job matches the filters' : 'No job has run yet'} />}
        pagination={pager.bind(jobs.data, jobs.isFetching)}
      />
    </Card>
  )
}
