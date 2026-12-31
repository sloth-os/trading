/** Lists of trials: one of an agent on its page, and the page with all trials of the user. */
import { Link, useNavigate } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { counted, formatDate } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Card, Change, DataTable, EmptyState, PageHeader, Time, useConfirm, useCursorPagination, useToast, type Column, type Tone } from '@/ui'

import { AiPage } from '../../copilot/AiNav'
import { isAtWork, useTrialMutations, useTrials, type Trial, type TrialStatus } from './api'
import { modelName, percent, rangeText } from './text'

const STATUS: Record<TrialStatus, { label: string; tone: Tone }> = {
  queued: { label: 'Queued', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  done: { label: 'Done', tone: 'success' },
  stopped: { label: 'Stopped early', tone: 'warning' },
  failed: { label: 'Failed', tone: 'danger' },
  canceled: { label: 'Canceled', tone: 'neutral' },
}

export function TrialStatusBadge({ status }: { status: TrialStatus }) {
  const info = STATUS[status]
  return (
    <Badge tone={info.tone} icon={status === 'done' || status === 'stopped' || status === 'failed'}>
      {info.label}
    </Badge>
  )
}

/** Ask, delete, and say what happened. */
export function useDeleteTrial(): (trial: Trial, onDeleted?: () => void) => Promise<void> {
  const { remove } = useTrialMutations()
  const confirm = useConfirm()
  const toast = useToast()
  return async (trial, onDeleted) => {
    const ok = await confirm({ title: `Delete trial ${trial.id}?`, description: isAtWork(trial.status) ? 'It is at work and is stopped first. Its repetitions, orders and reports are deleted.' : 'Its repetitions, orders and reports are deleted. The agent stays.', confirmLabel: 'Delete trial', tone: 'danger' })
    if (!ok) return
    announce(remove.mutateAsync(trial.id, { onSuccess: onDeleted }), { onSuccess: () => toast.success('Trial deleted'), onError: (error) => toast.error('Could not delete the trial', error) })
  }
}

export function TrialsTable({ agentId }: { agentId?: number }) {
  const navigate = useNavigate()
  const pager = useCursorPagination('trials', 20)
  const trials = useTrials({ agentId, cursor: pager.cursor, limit: pager.limit })
  const deleteTrial = useDeleteTrial()
  const columns: Column<Trial>[] = [
    {
      id: 'trial',
      header: 'Trial',
      cell: (row) => (
        <div className="min-w-0">
          <Link to={`/ai/agents/trials/${row.id}`} className="font-medium whitespace-nowrap text-accent-text hover:underline">
            Trial {row.id}
          </Link>
          {agentId === undefined ? <p className="text-xs break-words text-muted">{row.agent_name}</p> : null}
        </div>
      ),
    },
    {
      id: 'status',
      header: 'Status',
      cell: (row) => (
        <div>
          <TrialStatusBadge status={row.status} />
          {row.failed_runs > 0 ? <p className="mt-0.5 text-xs text-muted">{counted(row.failed_runs, 'failed run')}</p> : null}
        </div>
      ),
    },
    {
      id: 'market',
      header: 'Market',
      hideBelow: 'md',
      cell: (row) => (
        <span className="text-xs">
          {row.market === 'generated' ? 'Generated, ' : ''}
          <span className="whitespace-nowrap">{formatDate(row.first_session)}</span> to <span className="whitespace-nowrap">{formatDate(row.last_session)}</span>
        </span>
      ),
    },
    { id: 'model', header: 'Model', hideBelow: 'lg', cell: (row) => <span className="text-xs break-words">{modelName(row)}</span> },
    { id: 'repetitions', header: 'Repetitions', align: 'right', hideBelow: 'md', cell: (row) => `${row.finished_repetitions} of ${row.repetitions}` },
    { id: 'median', header: 'Median return', align: 'right', cell: (row) => <Change value={row.spreads.total_return?.median} kind="percent" /> },
    { id: 'range', header: 'Range', align: 'right', hideBelow: 'lg', cell: (row) => <span className="tnum text-xs">{row.spreads.total_return === null ? '—' : rangeText(row.spreads.total_return, percent)}</span> },
    { id: 'created', header: 'Started', hideBelow: 'lg', nowrap: true, cell: (row) => <Time value={row.created_at} format="relative" /> },
  ]
  return (
    <DataTable
      caption={agentId === undefined ? 'Trials' : 'Trials of the agent'}
      columns={columns}
      rows={trials.data?.items}
      rowKey={(row) => row.id}
      loading={trials.isPending}
      refreshing={trials.isPlaceholderData}
      error={trials.error}
      onRetry={() => void trials.refetch()}
      empty={<EmptyState compact title="No trials yet" description="A model decides differently each time it is asked. “Repeat and compare” on the page of an agent shows how far its results lie apart over the same market." />}
      onRowClick={(row) => void navigate(`/ai/agents/trials/${row.id}`)}
      rowLabel={(row) => `trial ${row.id}`}
      rowActions={(row) => [{ label: 'Delete', tone: 'danger', onSelect: () => void deleteTrial(row) }]}
      pagination={pager.bind(trials.data, trials.isFetching)}
    />
  )
}

export function TrialsPage() {
  useProvidePageContext({ page: 'Trials of trading agents' })
  return (
    <AiPage>
      <PageHeader
        eyebrow={
          <Link to="/ai/agents" className="text-accent-text hover:underline">
            Trading agents
          </Link>
        }
        title="Trials"
        description="A trial repeats one agent several times over the same market and shows how far the results lie apart. Its accounts are separate from yours and appear nowhere else."
      />
      <Card flush>
        <TrialsTable />
      </Card>
    </AiPage>
  )
}
