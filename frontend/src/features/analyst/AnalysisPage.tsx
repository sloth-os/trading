/** One analysis: job progress while it runs, then the signal, the report and the data the model saw. */
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { isApiError } from '@/lib/api'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, EmptyState, ErrorState, KeyValueList, PageHeader, RefreshFailed, SkeletonText, Spinner, Time, useConfirm, useToast } from '@/ui'
import { Markdown } from '@/ui/Markdown'

import { AiPage } from '../copilot/AiNav'
import { useSteady } from '../copilot/steady'
import { useWorldNames, WorldName } from '../simulator/WorldName'
import { horizonLabel, isRunning, useAnalysis, useAnalysisJob, useAnalysisMutations } from './api'
import { DataPack } from './DataPack'
import { OutcomesCard } from './OutcomesCard'
import { parseSignal } from './signal'
import { SignalCard } from './SignalCard'
import { AnalysisStatusBadge, isDemoAnalysis } from './Status'

function count(value: unknown): string {
  return typeof value === 'number' ? value.toLocaleString('en-US') : '0'
}

/** Keyed by analysis: what is under way for one does not belong to the next. */
export function AnalysisPage() {
  const { analysisId } = useParams()
  return <AnalysisView key={analysisId} id={Number(analysisId)} />
}

function AnalysisView({ id }: { id: number }) {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const analysisId = Number.isInteger(id) && id > 0 ? id : null
  const analysis = useAnalysis(analysisId)
  const data = analysis.data
  const running = isRunning(data)
  // This page opens under the pointer that pressed "Analyze": a double click must not cancel what it has started.
  const steady = useSteady(running, true)
  const job = useAnalysisJob(data?.job_id ?? null, running)
  const { remove, cancel } = useAnalysisMutations()
  const replay = useWorldNames().isReplay(data?.world_id)
  const selection = useSelection()
  useProvidePageContext({ page: 'Analysis', symbol: data?.symbol })

  if (analysisId === null || (isApiError(analysis.error) && analysis.error.status === 404)) {
    return (
      <AiPage>
        <EmptyState title="This analysis does not exist" description="It may have been deleted." action={<Button asChild><Link to="/ai/analyst">Back to the analyst</Link></Button>} />
      </AiPage>
    )
  }
  if (analysis.isPending) {
    return (
      <AiPage>
        <Card>
          <SkeletonText lines={6} />
        </Card>
      </AiPage>
    )
  }
  if (!data) {
    return (
      <AiPage>
        <ErrorState error={analysis.error} onRetry={() => void analysis.refetch()} />
      </AiPage>
    )
  }

  const signal = parseSignal(data.signal)
  const demo = isDemoAnalysis(data)
  const usage = data.usage as Record<string, unknown>
  const progress = Math.round(Math.min(1, Math.max(0, job.data?.progress ?? (data.status === 'running' ? 0.1 : 0))) * 100)

  /** The ticket and the form of the analyst work in the selected world: they open in the one of this report. */
  const selectWorld = () => {
    if (selection.worldId !== data.world_id && selection.worlds.some((world) => world.id === data.world_id)) selection.setWorld(data.world_id)
  }

  const onDelete = async () => {
    const ok = await confirm({ title: `Delete the ${data.symbol} analysis?`, description: 'The report, its signal and its data pack are deleted, and it no longer counts in the scorecard.', confirmLabel: 'Delete analysis', tone: 'danger' })
    if (!ok) return
    announce(remove.mutateAsync(data.id, { onSuccess: () => void navigate('/ai/analyst') }), { onSuccess: () => toast.success('Analysis deleted'), onError: (error) => toast.error('Could not delete the analysis', error) })
  }

  const onCancel = () => {
    if (steady && data.job_id !== null) announce(cancel.mutateAsync(data.job_id), { onSuccess: () => toast.info('Cancel requested'), onError: (error) => toast.error('Could not cancel the analysis', error) })
  }

  return (
    <AiPage>
      <PageHeader
        eyebrow={<Link to="/ai/analyst" className="text-accent-text hover:underline">Analyst</Link>}
        name={`${data.symbol} analysis`}
        title={
          <span className="flex flex-wrap items-center gap-2">
            {data.symbol} analysis <AnalysisStatusBadge status={data.status} />
          </span>
        }
        description={
          <>
            {horizonLabel(data.horizon)} horizon. World: <WorldName worldId={data.world_id} />. Data up to <Time value={data.as_of} world={replay} />; later prices are not part of this report.
          </>
        }
        actions={
          <>
            <Button asChild>
              <Link to={`/ai/analyst?symbol=${encodeURIComponent(data.symbol)}&horizon=${encodeURIComponent(data.horizon)}`} onClick={selectWorld}>
                Analyze again
              </Link>
            </Button>
            <Button variant="danger-ghost" onClick={() => void onDelete()} disabled={running}>
              Delete
            </Button>
          </>
        }
      />
      <RefreshFailed queries={[analysis]} />
      {running ? (
        <Card title="The analysis is running">
          <div className="flex flex-col gap-3" role="status">
            <p className="flex items-center gap-2 text-sm">
              <Spinner size={16} /> {job.data?.message || (data.status === 'queued' ? 'Waiting for a free worker.' : 'Preparing the data pack and asking the model.')}
            </p>
            <div role="progressbar" aria-label="Progress of the analysis" aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress} className="h-1.5 w-full max-w-md overflow-hidden rounded-full bg-surface-3">
              <div className="h-full rounded-full bg-accent transition-[width] motion-reduce:transition-none" style={{ width: `${Math.max(progress, 4)}%` }} />
            </div>
            <p className="text-xs text-muted">You can leave this page: the report is kept and listed in the history.</p>
            {data.job_id !== null ? (
              <div>
                <Button size="sm" onClick={onCancel} loading={cancel.isPending} aria-disabled={!steady || undefined}>
                  Cancel
                </Button>
              </div>
            ) : null}
          </div>
        </Card>
      ) : null}
      {data.status === 'failed' ? (
        <Callout tone="danger" title="The analysis failed">
          {data.error || 'The model request did not succeed.'} Check the model provider in Settings, then analyze again.
        </Callout>
      ) : null}
      {data.status === 'refused' ? (
        <Callout tone="warning" title="The model declined this request">
          {data.error || 'No report was written. The request was not rephrased or retried.'}
        </Callout>
      ) : null}
      {data.status === 'canceled' ? <Callout tone="info">The analysis was canceled before a report was written.</Callout> : null}
      {signal ? <SignalCard signal={signal} symbol={data.symbol} demo={demo} onTrade={selectWorld} /> : null}
      {signal && data.outcomes && data.outcomes.length > 0 ? <OutcomesCard outcomes={data.outcomes} rating={signal.rating} symbol={data.symbol} /> : null}
      {data.report_md ? (
        <Card
          title={
            <span className="flex flex-wrap items-center gap-2">
              Report <Badge tone="info">AI-generated</Badge>
              {demo ? <Badge tone="warning">Demo output</Badge> : null}
            </span>
          }
          description="Written by a model from the data pack. It can be wrong or incomplete; it is not investment advice."
        >
          <Markdown className="text-sm">{data.report_md}</Markdown>
        </Card>
      ) : null}
      <Card title="About this analysis">
        <KeyValueList
          layout="grid"
          items={[
            { label: 'World', value: <WorldName worldId={data.world_id} /> },
            { label: 'Data as of', value: <Time value={data.as_of} world={replay} /> },
            { label: 'Requested', value: <Time value={data.created_at} /> },
            { label: 'Finished', value: data.finished_at ? <Time value={data.finished_at} /> : 'Not yet' },
            { label: 'Model', value: demo ? 'Demo model (not an LLM)' : data.model || 'Provider default' },
            { label: 'Tokens', value: `${count(usage.input_tokens)} in, ${count(usage.output_tokens)} out${usage.estimated === true ? ' (estimated)' : ''}` },
          ]}
        />
      </Card>
      <Card title="Data used" description="The data pack the platform computed and sent to the model. Every number in the report should trace back to it.">
        <DataPack pack={data.data_pack} simulated={replay} />
      </Card>
    </AiPage>
  )
}
