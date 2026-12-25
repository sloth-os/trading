/** One trial: progress, the spread of its repetitions, the alternatives, and another trial laid over it. */
import { useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { TimeSeriesChart } from '@/charts'
import { errorMessage, isApiError, isUnanswered } from '@/lib/api'
import { counted, formatMoney, formatPrice, formatQty } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, Change, DataTable, Drawer, EmptyState, ErrorState, Field, KeyValueList, PageHeader, RefreshFailed, Select, SkeletonText, Spinner, StatTile, Time, useConfirm, useToast, type Column } from '@/ui'

import { AiPage } from '../../copilot/AiNav'
import { useAgents, type RunStatus } from '../api'
import { RunStatusBadge } from '../Status'
import { TrainingBadge, trainingText } from '../training'
import { isAtWork, useRepetition, useTrial, useTrialMutations, useTrials, type Alternative, type Repetition, type Spread, type Trial, type TrialDetail } from './api'
import { alternativeName, comparisonSeries, comparisonText, count, DEMO_TEXT, differencesText, failedText, limitsText, marketText, modelName, money, percent, progressShare, progressText, rangeText, trialName, trialSeries } from './text'
import { TrialStatusBadge, useDeleteTrial } from './Trials'

const positive = (text: string | null | undefined): number | null => {
  const value = Number(text)
  return Number.isInteger(value) && value > 0 ? value : null
}

function Progress({ trial }: { trial: Trial }) {
  const share = progressShare(trial)
  return (
    <Card title="At work">
      <div className="flex flex-col gap-2">
        <p role="status" className="tnum flex items-center gap-2 text-sm font-medium">
          <Spinner size={14} /> {progressText(trial)}
        </p>
        <div role="progressbar" aria-label="Progress of the trial" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share * 100)} className="h-2 w-full overflow-hidden rounded-full bg-surface-2">
          <div className="h-full rounded-full bg-accent transition-[width] duration-300 motion-reduce:transition-none" style={{ width: `${share * 100}%` }} />
        </div>
        <p className="text-xs text-muted">You can leave this page: the trial goes on on the server. Finished repetitions appear below and stay, whatever happens to the rest.</p>
      </div>
    </Card>
  )
}

function SpreadTile({ label, spread, format }: { label: string; spread: Spread; format: (value: number) => string }) {
  return <StatTile label={label} value={format(spread.median)} hint={`Range: ${rangeText(spread, format)}`} />
}

function Spreads({ trial }: { trial: Trial }) {
  const { total_return, max_drawdown, trades, costs } = trial.spreads
  if (total_return === null || max_drawdown === null || trades === null || costs === null) return null
  return (
    <section aria-label="Median and range of the repetitions" className="grid grid-cols-2 gap-3 page-lg:grid-cols-4">
      <SpreadTile label="Return, median" spread={total_return} format={percent} />
      <SpreadTile label="Largest decline, median" spread={max_drawdown} format={percent} />
      <SpreadTile label="Trades, median" spread={trades} format={count} />
      <SpreadTile label="Costs, median" spread={costs} format={money} />
    </section>
  )
}

function Alternatives({ trial }: { trial: Trial }) {
  if (trial.alternatives === null || trial.finished_repetitions === 0) return null
  const columns: Column<Alternative>[] = [
    { id: 'alternative', header: 'Alternative', cell: (row) => <div>{alternativeName(row)}{row.note ? <p className="text-xs text-muted">{row.note}</p> : null}</div> },
    { id: 'better', header: 'The agent earned more', align: 'right', cell: (row) => (row.better === null ? '—' : `in ${row.better} of ${trial.finished_repetitions}`) },
    { id: 'return', header: 'Its return', align: 'right', cell: (row) => <Change value={row.total_return} kind="percent" /> },
    { id: 'decline', header: 'Its largest decline', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.max_drawdown} kind="percent" noArrow /> },
  ]
  return (
    <Card title="Against the alternatives" description={`In how many of the ${trial.finished_repetitions} finished repetitions the agent ended with a higher return. All of them trade the same days with the same cash.`} flush>
      <DataTable caption="The agent against the alternatives" columns={columns} rows={trial.alternatives} rowKey={(row) => row.key} />
    </Card>
  )
}

function RepetitionDrawer({ trial, number, onClose }: { trial: Trial; number: number | null; onClose: () => void }) {
  const detail = useRepetition(trial.id, number)
  const data = detail.data
  return (
    <Drawer open={number !== null} onOpenChange={(open) => !open && onClose()} title={`Repetition ${number ?? ''}`} description="The reports of the agent and the orders it placed on the account of this repetition." widthClass="w-[min(44rem,calc(100vw-2rem))]">
      {data ? (
        <div className="flex flex-col gap-5">
          {data.note ? <Callout tone="warning">{data.note}</Callout> : null}
          <section aria-label="Reports" className="flex flex-col gap-2">
            <h3 className="text-sm font-semibold">Reports of the runs</h3>
            <ol className="flex flex-col gap-2">
              {data.runs.map((run) => (
                <li key={run.number} className="rounded-md border border-line p-3 text-sm">
                  <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
                    Run {run.number}, <Time value={run.world_ts} world /> <RunStatusBadge status={run.status as RunStatus} /> {run.orders} {run.orders === 1 ? 'order' : 'orders'}, {run.tokens.toLocaleString('en-US')} tokens
                  </p>
                  {run.error ? <p className="mt-1 break-words text-danger">{run.error}</p> : null}
                  {run.summary ? <p className="mt-1 break-words whitespace-pre-wrap">{run.summary}</p> : run.error ? null : <p className="mt-1 text-muted">No report.</p>}
                  {run.actions.length > 0 ? (
                    <ul className="mt-1 list-disc pl-5 text-muted">
                      {run.actions.map((action, index) => (
                        <li key={index} className="break-words">
                          {action}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </li>
              ))}
            </ol>
          </section>
          <section aria-label="Orders" className="flex flex-col gap-2">
            <h3 className="text-sm font-semibold">Orders</h3>
            {data.orders.length === 0 ? <p className="text-sm text-muted">No order was placed.</p> : null}
            <ul className="flex flex-col gap-1.5">
              {data.orders.map((order, index) => (
                <li key={index} className="rounded-md border border-line px-3 py-2 text-sm">
                  <span className="font-medium">
                    {order.side === 'sell' ? 'Sell' : 'Buy'} {order.qty === null ? formatMoney(order.notional) : formatQty(order.qty)} {order.symbol}
                  </span>{' '}
                  <span className="text-muted">
                    {order.type.replace(/_/g, ' ')}
                    {order.limit_price ? `, limit ${formatPrice(order.limit_price, { exact: true })}` : ''}
                    {order.stop_price ? `, stop ${formatPrice(order.stop_price, { exact: true })}` : ''}, {order.status.replace(/_/g, ' ')}
                    {order.avg_fill_price ? ` at ${formatPrice(order.avg_fill_price)}` : ''}
                  </span>
                  <p className="text-xs text-muted">
                    <Time value={order.submitted_ts} world />
                    {order.source === 'system' ? ', placed by the platform' : ''}
                    {order.reject_reason ? `. ${order.reject_reason}` : ''}
                  </p>
                </li>
              ))}
            </ul>
          </section>
        </div>
      ) : detail.error ? (
        <ErrorState error={detail.error} onRetry={() => void detail.refetch()} compact />
      ) : (
        <SkeletonText lines={6} />
      )}
    </Drawer>
  )
}

function Repetitions({ trial }: { trial: TrialDetail }) {
  const [open, setOpen] = useState<number | null>(null)
  const columns: Column<Repetition>[] = [
    { id: 'number', header: 'Repetition', cell: (row) => <div><span className="tnum">{row.number}</span>{row.note ? <p className="max-w-sm text-xs text-muted">{row.note}</p> : null}</div> },
    { id: 'return', header: 'Return', align: 'right', sortValue: (row) => row.figures.total_return, cell: (row) => <Change value={row.figures.total_return} kind="percent" /> },
    { id: 'decline', header: 'Largest decline', align: 'right', sortValue: (row) => row.figures.max_drawdown, cell: (row) => <Change value={row.figures.max_drawdown} kind="percent" noArrow /> },
    { id: 'trades', header: 'Trades', align: 'right', cell: (row) => count(row.figures.trades) },
    { id: 'costs', header: 'Costs', align: 'right', hideBelow: 'md', cell: (row) => <span className="tnum">{money(row.figures.costs)}</span> },
    { id: 'end', header: 'Value at the end', align: 'right', hideBelow: 'md', cell: (row) => <span className="tnum">{money(row.figures.end_equity)}</span> },
    { id: 'tokens', header: 'Tokens', align: 'right', hideBelow: 'lg', cell: (row) => row.usage.total_tokens.toLocaleString('en-US') },
  ]
  return (
    <Card title="Repetitions" description="Open one to read the reports of the agent and its orders." flush>
      <DataTable
        caption="Repetitions of the trial"
        columns={columns}
        rows={trial.results}
        rowKey={(row) => row.number}
        onRowClick={(row) => setOpen(row.number)}
        rowLabel={(row) => `Open repetition ${row.number}`}
        empty={<EmptyState compact title="No finished repetition" description={isAtWork(trial.status) ? 'The first one appears here when it is finished.' : 'The trial ended before a repetition was finished.'} />}
      />
      <RepetitionDrawer trial={trial} number={open} onClose={() => setOpen(null)} />
    </Card>
  )
}

function spreadCell(spread: Spread | null, format: (value: number) => string) {
  if (spread === null) return <span className="text-xs text-muted">Fewer than two finished repetitions</span>
  return (
    <span className="tnum">
      {format(spread.median)} <span className="block text-xs text-muted">{rangeText(spread, format)}</span>
    </span>
  )
}

const ROWS: readonly { label: string; cell: (trial: Trial) => ReactNode }[] = [
  { label: 'Agent', cell: (trial) => <span className="text-xs break-words">{trial.agent_name}</span> },
  { label: 'Model', cell: (trial) => <span className="text-xs break-words">{modelName(trial)}</span> },
  { label: 'Repetitions', cell: (trial) => trial.finished_repetitions },
  { label: 'Return', cell: (trial) => spreadCell(trial.spreads.total_return, percent) },
  { label: 'Largest decline', cell: (trial) => spreadCell(trial.spreads.max_drawdown, percent) },
  { label: 'Trades', cell: (trial) => spreadCell(trial.spreads.trades, count) },
  { label: 'Costs', cell: (trial) => spreadCell(trial.spreads.costs, money) },
]

function SideBySide({ trials }: { trials: readonly [TrialDetail, TrialDetail] }) {
  const series = useMemo(() => comparisonSeries(trials), [trials])
  const columns: Column<(typeof ROWS)[number]>[] = [
    { id: 'figure', header: 'Median and range', cell: (row) => row.label },
    ...trials.map((trial) => ({ id: String(trial.id), header: `Trial ${trial.id}`, align: 'right' as const, cell: (row: (typeof ROWS)[number]) => row.cell(trial) })),
  ]
  const sentence = comparisonText(trials[0], trials[1])
  const differences = differencesText(trials[0], trials[1])
  return (
    <div className="flex flex-col gap-4">
      {sentence ? <p className="text-sm">{sentence}</p> : null}
      {differences ? <Callout tone="warning">{differences}</Callout> : null}
      <DataTable caption="The two trials side by side" columns={columns} rows={ROWS} rowKey={(row) => row.label} />
      <TimeSeriesChart title="Both trials over the same days" description="Change since the start. Strong: the median of the repetitions. Thin: the lowest and the highest value of each day." series={series} formatValue={percent} baseline={0} height={300} />
    </div>
  )
}

function CompareCard({ trial }: { trial: TrialDetail }) {
  const navigate = useNavigate()
  const [search, setSearch] = useSearchParams()
  const others = useTrials({ comparableTo: trial.id, limit: 100 })
  const agents = useAgents({ limit: 100 })
  const chosen = positive(search.get('with'))
  const other = useTrial(chosen === trial.id ? null : chosen)
  const items = others.data?.items ?? []
  const agentOptions = (agents.data?.items ?? []).map((agent) => ({ value: String(agent.id), label: agent.name }))
  const [agentId, setAgentId] = useState(trial.agent_id === null ? '' : String(trial.agent_id))
  const comparable = other.data && items.some((item) => item.id === other.data.id)
  return (
    <Card title="Lay another trial over this one" description="Two models, or two wordings of the instructions, are compared by repeating both over the same market, days, rhythm and cash.">
      <div className="flex flex-col gap-4">
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Other trial" hint={others.data && items.length === 0 ? 'No other trial covers the same market yet: start one here.' : undefined} error={others.error ? 'The trials could not be loaded.' : undefined}>
            <Select
              value={comparable ? String(chosen) : ''}
              onValueChange={(id) => setSearch(id === '' ? {} : { with: id }, { replace: true, preventScrollReset: true })}
              disabled={items.length === 0}
              options={[{ value: '', label: 'None' }, ...items.map((item) => ({ value: String(item.id), label: `${trialName(item)}: ${modelName(item)}` }))]}
            />
          </Field>
          <Field label="Repeat an agent over the same market" hint="The agent as it is now: change its model or its instructions first, or choose another agent.">
            <div className="flex gap-2">
              <Select aria-label="Agent to repeat over the same market" value={agentId} onValueChange={setAgentId} placeholder="Choose an agent" options={agentOptions} />
              <Button disabled={agentId === ''} onClick={() => void navigate(`/ai/agents/${agentId}/trials/new?market_of=${trial.id}`)}>
                Go on
              </Button>
            </div>
          </Field>
        </div>
        {comparable && other.data ? <SideBySide trials={[trial, other.data]} /> : null}
      </div>
    </Card>
  )
}

function Report({ trial }: { trial: TrialDetail }) {
  const series = useMemo(() => trialSeries(trial), [trial])
  if (trial.finished_repetitions === 0) return null
  const failed = failedText(trial)
  return (
    <>
      {failed ? <Callout tone="warning">{failed}</Callout> : null}
      {trial.provider.demo ? <Callout tone="info" title="The spread is zero because this is the demo model">{DEMO_TEXT}</Callout> : null}
      {trial.finished_repetitions === 1 ? <Callout tone="info">A median and a range need at least two finished repetitions. There is one so far.</Callout> : null}
      <Spreads trial={trial} />
      <Alternatives trial={trial} />
      <TimeSeriesChart title="Every repetition and the alternatives" description="Change since the start, after costs. Each thin line is one repetition of the same agent over the same market." series={series} formatValue={percent} baseline={0} height={340} />
      <Card title="What this shows, and what not">
        <p className="max-w-3xl text-sm">{limitsText(trial)}</p>
      </Card>
      <CompareCard trial={trial} />
    </>
  )
}

function Setup({ trial }: { trial: TrialDetail }) {
  const { usage } = trial
  return (
    <Card title="What was repeated">
      <div className="flex flex-col gap-3">
        <KeyValueList
          items={[
            { label: 'Agent', value: trial.agent_id === null ? `${trial.agent_name} (deleted since)` : <Link to={`/ai/agents/${trial.agent_id}`} className="text-accent-text hover:underline">{trial.agent_name}</Link> },
            { label: 'Model', value: modelName(trial) },
            { label: 'Training date', value: <span className="inline-flex flex-wrap items-center gap-2"><TrainingBadge training={trial.training} /></span>, hint: trainingText(trial.training) },
            { label: 'Symbols', value: (trial.config.universe?.symbols ?? []).join(', ') || 'Any' },
            { label: 'Cash at the start', value: formatMoney(trial.starting_cash) },
            ...(trial.strategy ? [{ label: 'Comparison strategy', value: `${trial.strategy.name}, version ${trial.strategy.version}` }] : []),
            { label: 'Tokens used', value: `${usage.total_tokens.toLocaleString('en-US')} in ${counted(usage.runs, 'run')}: ${usage.input_tokens.toLocaleString('en-US')} in, ${usage.output_tokens.toLocaleString('en-US')} out${usage.estimated ? ' (partly estimated)' : ''}` },
            { label: 'Started', value: <Time value={trial.created_at} /> },
            { label: 'Finished', value: trial.finished_at ? <Time value={trial.finished_at} /> : 'Not yet' },
          ]}
        />
        <details className="rounded-md border border-line px-3 py-2">
          <summary className="cursor-pointer text-sm font-medium">Instructions at the start of the trial</summary>
          <p className="mt-2 max-w-3xl text-sm break-words whitespace-pre-wrap">{trial.instructions || 'No instructions: the agent follows the platform’s default brief only.'}</p>
        </details>
      </div>
    </Card>
  )
}

/** Keyed by trial: an open repetition and the choices for a comparison belong to one trial. */
export function TrialPage() {
  const params = useParams()
  return <TrialView key={params.trialId} trialId={positive(params.trialId)} />
}

function TrialView({ trialId }: { trialId: number | null }) {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const trial = useTrial(trialId)
  const { cancel } = useTrialMutations()
  const deleteTrial = useDeleteTrial()
  useProvidePageContext({ page: 'Trial of a trading agent' })
  if (trialId === null || (isApiError(trial.error) && trial.error.status === 404)) {
    return (
      <AiPage>
        <EmptyState title="This trial does not exist" description="It may have been deleted." action={<Button asChild><Link to="/ai/agents/trials">Back to the trials</Link></Button>} />
      </AiPage>
    )
  }
  if (!trial.data) {
    return (
      <AiPage>
        {trial.isPending ? (
          <Card>
            <SkeletonText lines={6} />
          </Card>
        ) : (
          <ErrorState error={trial.error} onRetry={() => void trial.refetch()} />
        )}
      </AiPage>
    )
  }
  const data = trial.data
  const atWork = isAtWork(data.status)
  const kept = data.finished_repetitions === 0 ? '' : ` ${data.finished_repetitions} finished ${data.finished_repetitions === 1 ? 'repetition is' : 'repetitions are'} kept.`
  const onCancel = async () => {
    const ok = await confirm({ title: 'Cancel this trial?', description: `The repetition at work is dropped.${kept}`, confirmLabel: 'Cancel the trial', cancelLabel: 'Go on', tone: 'danger' })
    if (ok) announce(cancel.mutateAsync(data.id), { onSuccess: () => toast.success('Trial canceled'), onError: (error) => toast.error('Could not cancel the trial', error) })
  }
  return (
    <AiPage>
      <PageHeader
        eyebrow={
          <Link to="/ai/agents/trials" className="text-accent-text hover:underline">
            Trials
          </Link>
        }
        name={`${trialName(data)} · Trial`}
        title={
          <span className="flex flex-wrap items-center gap-2">
            {trialName(data)} <TrialStatusBadge status={data.status} />
            <Badge tone="neutral">{counted(data.repetitions, 'repetition')}</Badge>
          </span>
        }
        description={`${marketText(data)}.`}
        actions={
          <>
            {atWork ? (
              <Button onClick={() => void onCancel()} loading={cancel.isPending}>
                Cancel trial
              </Button>
            ) : null}
            <Button variant="danger-ghost" onClick={() => void deleteTrial(data, () => void navigate('/ai/agents/trials'))}>
              Delete
            </Button>
          </>
        }
      />
      <RefreshFailed queries={[trial]} />
      {atWork && cancel.error && !isUnanswered(cancel.error) ? <Callout tone="danger">{errorMessage(cancel.error, 'The trial could not be canceled.')}</Callout> : null}
      {atWork ? <Progress trial={data} /> : null}
      {!atWork && data.error ? (
        <Callout tone={data.status === 'failed' ? 'danger' : 'warning'} title={data.status === 'failed' ? 'The trial failed' : data.status === 'canceled' ? 'The trial was canceled' : 'The trial stopped early'}>
          {data.error}
          {kept}
        </Callout>
      ) : null}
      <Report trial={data} />
      <Repetitions trial={data} />
      <Setup trial={data} />
    </AiPage>
  )
}
