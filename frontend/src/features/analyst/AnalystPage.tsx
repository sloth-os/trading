/** The AI analyst: request a report for a symbol and horizon, and the history of reports. */
import { useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { SelectionError } from '@/app/SelectionError'
import { errorMessage } from '@/lib/api'
import { formatPercent } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Card, DataTable, EmptyState, Field, PageHeader, RadioGroup, SymbolInput, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { showMessage, useRefusedFocus } from '../auth/focus'
import { AiPage } from '../copilot/AiNav'
import { AnswerNotice } from '../providers/AnswerNotice'
import { answeringProvider } from '../providers/answering'
import { useProviders } from '../providers/api'
import { answerInWords, ProviderPicker, type ProviderChoice } from '../providers/ProviderPicker'
import { useWorldNames } from '../simulator/WorldName'
import { HORIZONS, horizonLabel, useAnalyses, useAnalysisMutations, type Analysis, type Horizon } from './api'
import { parseSignal } from './signal'
import { RatingBadge } from './SignalCard'
import { AnalysisStatusBadge } from './Status'

export function AnalystPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const selection = useSelection()
  const [searchParams] = useSearchParams()
  const [symbol, setSymbol] = useState((searchParams.get('symbol') ?? '').toUpperCase())
  const [horizon, setHorizon] = useState<Horizon>(() => (Object.keys(HORIZONS) as Horizon[]).find((key) => key === searchParams.get('horizon')) ?? 'swing')
  const providers = useProviders()
  const [choice, setChoice] = useState<ProviderChoice>({ providerId: null, model: '' })
  const answer = providers.data ? answeringProvider(providers.data, choice) : null
  const modelPart = useRef<HTMLDetailsElement>(null)
  const [errors, setErrors] = useState<{ symbol?: string }>({})
  const form = useRefusedFocus(errors)
  const [failure, setFailure] = useState<string | null>(null)
  const whenGone = useWhenGone()
  const worlds = useWorldNames()
  const pager = useCursorPagination('analyses', 25)
  const analyses = useAnalyses({ cursor: pager.cursor, limit: pager.limit })
  const { create, remove } = useAnalysisMutations()
  // The report would be about the live market, whichever world is selected.
  const worldUnknown = selection.worldId === null && (selection.loading || selection.error !== null)
  useProvidePageContext({ page: 'Analyst', symbol: symbol || undefined })

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setFailure(null)
    const wanted = symbol.trim().toUpperCase()
    if (!wanted) {
      setErrors({ symbol: 'Choose a symbol to analyze.' })
      return
    }
    setErrors({})
    if (!answer?.provider || worldUnknown) return
    const unsure = `The analysis of ${wanted} may have been started. Look at the list of analyses before you start it again.`
    announce(
      create.mutateAsync(
        // The provider that the page names, also when it is the default one: the request goes to no other.
        { symbol: wanted, horizon, world_id: selection.worldId ?? 1, provider_id: answer.provider.id, model: answer.chosen && !answer.missed ? choice.model : '' },
        { onSuccess: (analysis) => void navigate(`/ai/analyst/${analysis.id}`), onError: (error) => setFailure(errorMessage(error, 'The analysis could not be started.', unsure)) },
      ),
      { onError: whenGone((error) => toast.error(`The analysis of ${wanted} could not be started`, error, unsure)) },
    )
  }

  const chooseModel = () => {
    if (!modelPart.current) return
    modelPart.current.open = true
    modelPart.current.querySelector('select')?.focus()
  }

  const onDelete = async (row: Analysis) => {
    const ok = await confirm({ title: `Delete the ${row.symbol} analysis?`, description: 'The report, its signal and its data pack are deleted, and it no longer counts in the scorecard.', confirmLabel: 'Delete analysis', tone: 'danger' })
    if (!ok) return
    announce(remove.mutateAsync(row.id), { onSuccess: () => toast.success('Analysis deleted'), onError: (error) => toast.error('Could not delete the analysis', error) })
  }

  const columns: Column<Analysis>[] = [
    {
      id: 'symbol',
      header: 'Symbol',
      cell: (row) => (
        <Link to={`/ai/analyst/${row.id}`} className="font-medium text-accent-text hover:underline">
          {row.symbol}
        </Link>
      ),
      narrow: (row) => <Time value={row.created_at} format="relative" />,
    },
    { id: 'horizon', header: 'Horizon', hideBelow: 'md', cell: (row) => horizonLabel(row.horizon) },
    {
      id: 'rating',
      header: 'Rating',
      cell: (row) => {
        const signal = parseSignal(row.signal)
        return signal ? <RatingBadge rating={signal.rating} /> : <span className="text-muted">None</span>
      },
    },
    {
      id: 'confidence',
      header: 'Confidence',
      align: 'right',
      hideBelow: 'md',
      cell: (row) => {
        const signal = parseSignal(row.signal)
        return signal?.confidence !== null && signal?.confidence !== undefined ? formatPercent(signal.confidence, { decimals: 0 }) : <span className="text-muted">None</span>
      },
    },
    { id: 'status', header: 'Status', cell: (row) => <AnalysisStatusBadge status={row.status} /> },
    { id: 'model', header: 'Model', hideBelow: 'lg', cell: (row) => <span className="font-mono text-xs">{row.model || 'Default'}</span> },
    { id: 'as_of', header: 'Data as of', hideBelow: 'lg', nowrap: true, times: true, cell: (row) => <Time value={row.as_of} world={worlds.isReplay(row.world_id)} /> },
    { id: 'world', header: 'World', hideBelow: 'lg', cell: (row) => worlds.name(row.world_id) },
    { id: 'created', header: 'Requested', hideBelow: 'md', nowrap: true, cell: (row) => <Time value={row.created_at} format="relative" /> },
  ]

  return (
    <AiPage>
      <PageHeader
        title="Analyst"
        description="A report on one symbol: the platform prepares a data pack (prices, technicals, fundamentals, headlines), a model reads it and returns a structured signal. You can see exactly what the model saw."
        actions={
          <Button asChild>
            <Link to="/ai/analyst/scorecard">Scorecard</Link>
          </Button>
        }
      />
      <Card title="Request a report">
        <form ref={form} onSubmit={submit} noValidate className="flex flex-col gap-4">
          <div className="grid gap-4 md:grid-cols-[minmax(0,16rem)_1fr]">
            <Field label="Symbol" error={errors.symbol} required hint={selection.world ? `Data of ${selection.world.name}${selection.isReplay ? ', up to its simulated time' : ''}.` : undefined}>
              <SymbolInput value={symbol} onValueChange={(value) => setSymbol(value.toUpperCase())} onSelect={(hit) => setSymbol(hit.symbol)} worldId={selection.worldId} allowFreeText placeholder="Search a symbol" />
            </Field>
            <fieldset className="flex flex-col gap-1.5">
              <legend className="mb-1 text-xs font-medium text-fg">Horizon</legend>
              <RadioGroup<Horizon> aria-label="Horizon" orientation="horizontal" value={horizon} onValueChange={setHorizon} options={(Object.keys(HORIZONS) as Horizon[]).map((key) => ({ value: key, label: HORIZONS[key].label, description: HORIZONS[key].meaning }))} />
            </fieldset>
          </div>
          <details ref={modelPart} className="rounded-md border border-line px-3 py-2">
            <summary className="cursor-pointer text-sm font-medium">
              Model{answer ? ': ' : ''}
              <span className="font-normal break-words">{answer ? answerInWords(answer, choice.model) : ''}</span>
            </summary>
            <div className="mt-3">
              <ProviderPicker value={choice} onChange={setChoice} />
            </div>
          </details>
          <AnswerNotice
            providers={providers}
            answer={answer}
            choose={(label) => (
              <Button variant="link" onClick={chooseModel}>
                {label}
              </Button>
            )}
          />
          {failure ? (
            <div ref={showMessage}>
              <Callout tone="danger">{failure}</Callout>
            </div>
          ) : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" variant="primary" loading={create.isPending} disabled={!answer?.provider || worldUnknown}>
              Analyze
            </Button>
            {worldUnknown ? <SelectionError /> : null}
          </div>
        </form>
      </Card>
      <Card title="History" flush>
        <DataTable
          caption="Analyses"
          columns={columns}
          rows={analyses.data?.items}
          rowKey={(row) => row.id}
          loading={analyses.isPending}
          refreshing={analyses.isFetching && !analyses.isPending}
          error={analyses.error}
          onRetry={() => void analyses.refetch()}
          empty={<EmptyState title="No analyses yet" description="Request a report above. It runs as a job; you can leave the page and come back." />}
          rowLabel={(row) => `${row.symbol}, analysis ${row.id}`}
          rowActions={(row) => [
            { label: 'Open', onSelect: () => void navigate(`/ai/analyst/${row.id}`) },
            { label: 'Delete', tone: 'danger' as const, onSelect: () => void onDelete(row) },
          ]}
          pagination={pager.bind(analyses.data, analyses.isFetching)}
        />
      </Card>
    </AiPage>
  )
}
