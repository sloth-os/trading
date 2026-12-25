/** "Repeat and compare": what to repeat over which market, and what that will take before it starts. */
import { useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'

import { useMeta } from '@/app/meta'
import { useProvidePageContext } from '@/app/pageContext'
import { errorMessage, isApiError } from '@/lib/api'
import { useDebounce } from '@/lib/hooks'
import { counted, formatMoney } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Card, CloseIcon, DateInput, EmptyState, ErrorState, Field, Input, KeyValueList, PageHeader, SegmentedControl, SkeletonText, Switch, SymbolInput, keepPlace, useToast } from '@/ui'

import { showMessage, useKeptFocus, useRefusedFocus } from '../../auth/focus'
import { AiPage } from '../../copilot/AiNav'
import { answeringProvider } from '../../providers/answering'
import { AnswerNotice } from '../../providers/AnswerNotice'
import { useProviders } from '../../providers/api'
import { DEMO_LABEL } from '../../providers/ProviderPicker'
import { StrategyPicker } from '../../strategies/StrategyPicker'
import { useAgent, type Agent } from '../api'
import { addSymbols } from '../form'
import { TrainingBadge, trainingText } from '../training'
import { useTrial, useTrialMutations, useTrialPlan, type TrialPlan } from './api'
import { defaultTrialForm, toTrialInput, validateTrialForm, type TrialFormErrors, type TrialFormState } from './form'
import { allowanceText, DEMO_TEXT, marketText, tokensText, trialName } from './text'

const MAYBE_STARTED = 'The trial may have been started. Look at the trials of the agent before you start it again.'
const SERVER_FIELDS: Record<string, keyof TrialFormErrors> = { start: 'start', end: 'end', sessions: 'sessions', symbols: 'symbols', decide_every: 'decideEvery', repetitions: 'repetitions', strategy_id: 'strategy' }

/** What the server says about single fields of the form. */
function serverErrors(error: unknown): TrialFormErrors {
  const errors: TrialFormErrors = {}
  for (const [field, message] of Object.entries(isApiError(error) ? error.fieldErrors : {})) {
    const key = SERVER_FIELDS[field.replace(/^body\./, '')]
    if (key) errors[key] = message
  }
  return errors
}

const positive = (text: string | null | undefined): number | null => {
  const value = Number(text)
  return Number.isInteger(value) && value > 0 ? value : null
}

function PlanCard({ plan, error, waiting, onRetry }: { plan: TrialPlan | undefined; error: unknown; waiting: boolean; onRetry: () => void }) {
  if (error) {
    return (
      <Card title="What this will take">
        <Callout tone="danger" title="This trial cannot start">
          <p>{errorMessage(error, 'The estimate could not be made.')}</p>
          {isApiError(error) && error.isValidation ? null : (
            <Button size="sm" className="mt-2" loading={waiting} onClick={onRetry}>
              Try again
            </Button>
          )}
        </Callout>
      </Card>
    )
  }
  if (!plan) {
    return (
      <Card title="What this will take">
        {waiting ? <SkeletonText lines={5} /> : <p className="text-sm text-muted">Fill in the form to see the number of runs, the tokens and whether the model can know the period.</p>}
      </Card>
    )
  }
  const allowance = allowanceText(plan)
  return (
    <Card title="What this will take" description={marketText(plan)}>
      <div aria-busy={waiting} className={waiting ? 'flex flex-col gap-3 opacity-60' : 'flex flex-col gap-3'}>
        <KeyValueList
          items={[
            { label: 'Runs of the agent', value: `${plan.runs}: ${counted(plan.repetitions, 'repetition')} of ${plan.decisions}` },
            { label: 'Model', value: plan.provider.demo ? DEMO_LABEL : `${plan.model} (${plan.provider.name})` },
            { label: 'Cash at the start', value: formatMoney(plan.starting_cash) },
            { label: 'Training date', value: <TrainingBadge training={plan.training} /> },
          ]}
        />
        <ul aria-label="Before you start" className="list-disc space-y-1.5 pl-5 text-sm">
          <li>{tokensText(plan)}</li>
          {allowance ? <li>{allowance}</li> : null}
          <li>{trainingText(plan.training)}</li>
          {plan.trades_directly ? <li>This agent normally proposes its trades. In a trial it places them itself, because nobody could approve them there. The same risk limits apply.</li> : null}
          <li>Your accounts, the agent’s journal and its schedule are not touched: every repetition gets an account and a copy of the agent of its own.</li>
        </ul>
        {plan.provider.demo ? <Callout tone="info">{DEMO_TEXT}</Callout> : null}
      </div>
    </Card>
  )
}

function TrialForm({ agent, sameMarketAs }: { agent: Agent; sameMarketAs: number | null }) {
  const navigate = useNavigate()
  const { create } = useTrialMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const syntheticOnly = useMeta().data?.data_mode === 'synthetic'
  const other = useTrial(sameMarketAs)
  const providers = useProviders()
  const answer = providers.data ? answeringProvider(providers.data, { providerId: agent.provider_id, model: agent.model }) : null
  const [state, setState] = useState<TrialFormState>(() => defaultTrialForm(agent.config.universe?.symbols ?? []))
  const [submitted, setSubmitted] = useState(false)
  /** The fields the last attempt was refused for. */
  const [refused, setRefused] = useState<TrialFormErrors>({})
  const form = useRefusedFocus(refused)
  const market = useKeptFocus<HTMLDivElement>()
  const [symbolText, setSymbolText] = useState('')
  const set = (changes: Partial<TrialFormState>) => setState((current) => ({ ...current, ...changes }))
  const found = validateTrialForm(state, sameMarketAs !== null)
  const valid = Object.keys(found).length === 0
  // The text of the request is what is debounced, so that typing asks the server once.
  const wanted = useDebounce(valid ? JSON.stringify(toTrialInput(state, sameMarketAs)) : '', 400)
  const plan = useTrialPlan(agent.id, wanted === '' ? null : JSON.parse(wanted))
  const told = serverErrors(create.error ?? (valid ? plan.error : null))
  const errors: TrialFormErrors = { ...told, ...(submitted ? found : { start: found.start && state.start ? found.start : told.start, end: found.end && state.end ? found.end : told.end }) }
  const generated = state.market === 'generated'

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setSubmitted(true)
    // A symbol that was typed and not added is one the user wants.
    const entered = generated ? { ...state, symbols: addSymbols(state.symbols, symbolText) } : state
    setState(entered)
    setSymbolText('')
    const wrong = validateTrialForm(entered, sameMarketAs !== null)
    setRefused(wrong)
    // Without the estimate nobody has been told which provider gets the instructions.
    if (Object.keys(wrong).length > 0 || !plan.data) return
    announce(
      create.mutateAsync(
        { agentId: agent.id, input: { ...toTrialInput(entered, sameMarketAs), expected_provider_id: plan.data.provider.id } },
        {
          onSuccess: (trial) => void navigate(`/ai/agents/trials/${trial.id}${sameMarketAs === null ? '' : `?with=${sameMarketAs}`}`),
          onError: (error) => setRefused(serverErrors(error)),
        },
      ),
      { onError: whenGone((error) => toast.error('The trial could not be started', error, MAYBE_STARTED)) },
    )
  }
  const addSymbol = (text: string) => {
    set({ symbols: addSymbols(state.symbols, text) })
    setSymbolText('')
  }

  return (
    <form ref={form} onSubmit={submit} noValidate aria-label="Trial" className="grid items-start gap-4 page-lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <div className="flex flex-col gap-4">
        <Card title="Market" description={sameMarketAs === null ? 'Every repetition starts on the same day with the same cash and trades the same prices.' : undefined}>
          {sameMarketAs !== null ? (
            <Callout tone="info" title={other.data ? `The same market as ${trialName(other.data)}` : `The same market as trial ${sameMarketAs}`}>
              {other.data ? `${marketText(other.data)}. ` : ''}Market, days, rhythm and cash come from that trial, so that the two can be laid over each other.{' '}
              <Link to={`/ai/agents/${agent.id}/trials/new`} className="text-accent-text hover:underline">
                Choose another market
              </Link>
            </Callout>
          ) : (
            <div ref={market} className="flex flex-col gap-4">
              <SegmentedControl
                aria-label="Market"
                value={state.market}
                onValueChange={(market) => set({ market })}
                options={[
                  { value: 'history', label: 'History' },
                  { value: 'generated', label: 'Generated market' },
                ]}
              />
              <p className="text-xs text-muted">{generated ? 'Prices drawn for this trial only. No model can know them, and nobody sees how they were drawn while the trial runs. All repetitions trade the same ones.' : syntheticOnly ? 'The prices of this installation between two dates. They are generated as well, but the same for every trial.' : 'Real prices between two dates. A model may remember them from its training.'}</p>
              {generated ? (
                <>
                  <Field label="Sessions" error={errors.sessions} className="max-w-xs" hint="Trading days of each repetition.">
                    <Input inputMode="numeric" value={state.sessions} onChange={(event) => set({ sessions: event.target.value })} />
                  </Field>
                  <Field label="Generated symbols" error={errors.symbols} hint="Only the built-in SYN- instruments exist in a generated market.">
                    <div
                      className="flex flex-col gap-2 sm:flex-row"
                      onKeyDown={(event) => {
                        // Not when the field took a match of its list, or waits for the matches.
                        if (event.key === 'Enter' && !event.defaultPrevented && symbolText.trim()) {
                          event.preventDefault()
                          addSymbol(symbolText)
                        }
                      }}
                    >
                      <SymbolInput value={symbolText} onValueChange={setSymbolText} onSelect={(hit) => addSymbol(hit.symbol)} allowFreeText several placeholder="SYN-ALFA" className="sm:max-w-xs" />
                      <Button onClick={() => addSymbol(symbolText)} disabled={!symbolText.trim()}>
                        Add
                      </Button>
                    </div>
                  </Field>
                  {state.symbols.length > 0 ? (
                    <ul aria-label="Symbols of the trial" className="flex flex-wrap gap-1.5">
                      {state.symbols.map((symbol) => (
                        <li key={symbol} className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-2 py-0.5 pr-1 pl-2.5 text-sm">
                          <span className="font-medium">{symbol}</span>
                          <button ref={keepPlace} type="button" aria-label={`Remove ${symbol}`} onClick={() => set({ symbols: state.symbols.filter((item) => item !== symbol) })} className="rounded-full p-0.5 text-muted hover:bg-surface-3 hover:text-fg">
                            <CloseIcon size={12} />
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </>
              ) : (
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="First day" error={errors.start} required>
                    <DateInput value={state.start} onValueChange={(start) => set({ start })} max={state.end || undefined} />
                  </Field>
                  <Field label="Last day" error={errors.end ?? errors.sessions} required>
                    <DateInput value={state.end} onValueChange={(end) => set({ end })} min={state.start || undefined} />
                  </Field>
                </div>
              )}
            </div>
          )}
        </Card>
        <Card title="Repetitions">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Repetitions" error={errors.repetitions} hint="2 to 10. More of them show the range better and cost more.">
              <Input inputMode="numeric" value={state.repetitions} onChange={(event) => set({ repetitions: event.target.value })} />
            </Field>
            {sameMarketAs === null ? (
              <Field label="A decision every … sessions" error={errors.decideEvery} hint="1 means before every session. The first decision always comes before the first one.">
                <Input inputMode="numeric" value={state.decideEvery} onChange={(event) => set({ decideEvery: event.target.value })} />
              </Field>
            ) : null}
          </div>
        </Card>
        <Card title="Alternatives" description="The agent is always compared with holding the benchmark and with holding its own symbols in equal parts from the first day.">
          <div className="flex flex-col gap-3">
            <Switch label="Compare with one of my strategies as well" description="It trades the same days with the same cash and the same costs." checked={state.compare} onCheckedChange={(compare) => set({ compare })} />
            {state.compare ? <StrategyPicker value={{ strategyId: state.strategyId, version: state.strategyVersion }} onChange={(picked) => set({ strategyId: picked.strategyId, strategyVersion: picked.version })} error={errors.strategy} /> : null}
          </div>
        </Card>
      </div>
      <div className="flex flex-col gap-4">
        {answer?.missed && answer.provider ? (
          <AnswerNotice
            providers={providers}
            answer={answer}
            choose={(label) => (
              <Link to={`/ai/agents/${agent.id}/edit`} className="text-accent-text hover:underline">
                {label}
              </Link>
            )}
          />
        ) : null}
        <PlanCard plan={valid ? plan.data : undefined} error={valid ? plan.error : null} waiting={valid && (plan.isFetching || wanted === '')} onRetry={() => void plan.refetch()} />
        {create.error ? (
          <div ref={showMessage}>
            <Callout tone="danger">{errorMessage(create.error, 'The trial could not start.', MAYBE_STARTED)}</Callout>
          </div>
        ) : null}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" loading={create.isPending} aria-disabled={(valid && !plan.data) || undefined}>
            Start the trial
          </Button>
          <Button asChild>
            <Link to={`/ai/agents/${agent.id}`}>Cancel</Link>
          </Button>
        </div>
      </div>
    </form>
  )
}

export function NewTrialPage() {
  const params = useParams()
  const [search] = useSearchParams()
  const agentId = positive(params.agentId)
  const agent = useAgent(agentId)
  const sameMarketAs = positive(search.get('market_of'))
  useProvidePageContext({ page: 'Repeat and compare', accountId: agent.data?.account_id })
  if (agentId === null || (isApiError(agent.error) && agent.error.status === 404)) {
    return (
      <AiPage>
        <EmptyState title="This agent does not exist" description="It may have been deleted." action={<Button asChild><Link to="/ai/agents">Back to the agents</Link></Button>} />
      </AiPage>
    )
  }
  return (
    <AiPage>
      <PageHeader
        eyebrow={
          <Link to={`/ai/agents/${agentId}`} className="text-accent-text hover:underline">
            {agent.data?.name ?? 'Agent'}
          </Link>
        }
        title="Repeat and compare"
        description="The same model with the same instructions decides differently each time, so one run and one curve prove nothing. A trial repeats the agent as it is now over one market and shows the spread."
      />
      {agent.data ? (
        <TrialForm key={`${agentId}-${sameMarketAs}`} agent={agent.data} sameMarketAs={sameMarketAs} />
      ) : agent.isPending ? (
        <Card>
          <SkeletonText lines={6} />
        </Card>
      ) : (
        <ErrorState error={agent.error} onRetry={() => void agent.refetch()} />
      )}
    </AiPage>
  )
}
