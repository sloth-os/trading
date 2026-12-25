/** The optimization form: a strategy, the test conditions, the parameter ranges to search and the objective. */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { formatNumber } from '@/lib/format'
import { useDebounce } from '@/lib/hooks'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Card, Checkbox, EmptyState, ErrorState, Field, Input, NumberInput, PageHeader, PlayIcon, Select, useToast } from '@/ui'

import { useBacktest } from '../backtests/api'
import { defaultRunConfig, runConfigFrom, toBacktestConfig, validateRunConfig, type RunConfigState } from '../backtests/config'
import { useRunDefaults } from '../backtests/NewBacktestPage'
import { RunConfigFields } from '../backtests/RunConfigFields'
import { StrategyPicker, usePickedSpec, type PickedStrategy } from '../strategies/StrategyPicker'
import { useOptimizationMutations, useWalkForwardPlan, type SearchRequest } from './api'
import { DEFAULT_SEARCH, gridSize, rangeCount, rangesFromSpec, toOptimizationConfig, validateSearch, type RangeState, type SearchState } from './search'
import { OBJECTIVES, type Objective } from './types'
import { ValidationFields } from './ValidationFields'

const MAYBE_STARTED = 'The optimization may have been started. Look at the list of optimizations before you start it again.'

function positiveInt(text: string | null): number | null {
  const value = Number(text)
  return text !== null && Number.isInteger(value) && value > 0 ? value : null
}

export function NewOptimizationPage() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const fromId = positiveInt(searchParams.get('from'))
  const source = useBacktest(fromId)
  const [picked, setPicked] = useState<PickedStrategy>({ strategyId: positiveInt(searchParams.get('strategy')), version: positiveInt(searchParams.get('version')) })
  const { spec, name: strategyName, loading: specLoading, error: specError } = usePickedSpec(picked)
  const defaults = useRunDefaults()
  const [config, setConfig] = useState<RunConfigState>(() => defaultRunConfig(null))
  const [search, setSearch] = useState<SearchState>(DEFAULT_SEARCH)
  const [name, setName] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const { create } = useOptimizationMutations()
  const toast = useToast()
  const whenGone = useWhenGone()

  // Coming from a backtest: reuse its test conditions, once.
  const copied = useRef(false)
  useEffect(() => {
    if (copied.current || !source.data) return
    copied.current = true
    setConfig({ ...runConfigFrom(source.data.config, null), params: {} })
  }, [source.data])

  // A newly picked strategy brings its universe and its declared search ranges.
  const seededFor = useRef<string | null>(null)
  useEffect(() => {
    if (!spec) return
    const key = `${picked.strategyId}:${picked.version ?? 'current'}`
    if (seededFor.current === key) return
    const first = seededFor.current === null
    seededFor.current = key
    setSearch((current) => ({ ...current, ranges: rangesFromSpec(spec) }))
    if (first && fromId !== null) return
    setConfig((current) => ({ ...current, symbols: Array.isArray(spec.universe) ? [...spec.universe] : [], benchmark: first ? defaults.benchmark : current.benchmark }))
  }, [spec, picked, fromId, defaults.benchmark])

  const today = new Date().toISOString().slice(0, 10)
  // A symbol that is still being typed holds up the start, but not the count of the windows.
  const { draft: pendingSymbol, ...configErrors } = validateRunConfig(config, defaults.limits)
  const searchErrors = validateSearch(search)
  const strategyError = picked.strategyId === null ? 'Choose the strategy to optimize.' : undefined
  const invalid = Object.keys(configErrors).length > 0 || Object.keys(searchErrors).length > 0 || strategyError !== undefined
  const grid = gridSize(search.ranges)
  const maxTrials = Number(search.maxTrials) || 0
  const setRange = (param: string, patch: Partial<RangeState>) => setSearch((current) => ({ ...current, ranges: { ...current.ranges, [param]: { ...(current.ranges[param] as RangeState), ...patch } } }))
  const show = <T,>(value: T): T | undefined => (submitted ? value : undefined)

  const request = (): SearchRequest | null => {
    if (invalid || picked.strategyId === null) return null
    const backtest = { ...toBacktestConfig(config), params: {}, data_mode: defaults.syntheticOnly ? ('market' as const) : config.dataMode }
    return { strategy_id: picked.strategyId, version: picked.version, config: toOptimizationConfig(search, backtest) }
  }

  // The server counts windows and backtests while the form is filled in; the text is compared, not the object.
  const walkForward = search.validation === 'walk_forward'
  const wanted = walkForward ? JSON.stringify(request()) : 'null'
  const settled = useDebounce(wanted, 400)
  const planRequest = useMemo(() => JSON.parse(settled) as SearchRequest | null, [settled])
  const plan = useWalkForwardPlan(planRequest)

  const submit = () => {
    setSubmitted(true)
    const input = request()
    if (input === null || pendingSymbol) return
    announce(create.mutateAsync({ ...input, name: name.trim() }, { onSuccess: (optimization) => void navigate(`/backtests/optimizations/${optimization.id}`) }), {
      onError: whenGone((error) => toast.error('The optimization could not be started', error, MAYBE_STARTED)),
    })
  }

  const ranges = Object.entries(search.ranges)
  return (
    <>
      <PageHeader
        eyebrow={<Link to="/backtests/optimizations">Optimizations</Link>}
        title="New optimization"
        description="Runs the strategy with many parameter sets, chooses the best on one part of the data and reports how the choice did on data the search never saw."
      />
      <form
        className="flex flex-col gap-4"
        noValidate
        onSubmit={(event) => {
          event.preventDefault()
          submit()
        }}
      >
        <Card title="Strategy">
          <div className="flex flex-col gap-3">
            <StrategyPicker value={picked} onChange={setPicked} error={show(strategyError)} />
            {specError ? <ErrorState compact error={specError} title="Could not load the strategy" /> : null}
            <Field label="Name of this run" labelAside="optional" hint="Defaults to the strategy’s name.">
              <Input value={name} maxLength={150} placeholder={strategyName ?? ''} onChange={(event) => setName(event.target.value)} />
            </Field>
          </div>
        </Card>

        <Card title="Parameter ranges" description="Each included parameter is tried from its minimum to its maximum in steps. The ranges start from those declared in the strategy.">
          {picked.strategyId === null ? (
            <p className="text-sm text-muted">Choose a strategy to see its parameters.</p>
          ) : ranges.length === 0 ? (
            specLoading ? (
              <p className="text-sm text-muted">Loading the parameters…</p>
            ) : (
              <EmptyState compact title="This strategy has no parameters" description="Add parameters in the strategy editor and use them in its expressions; then they can be searched." />
            )
          ) : (
            <div className="flex flex-col gap-3">
              <ul className="flex flex-col gap-2" aria-label="Parameter ranges">
                {ranges.map(([param, range]) => {
                  const count = range.include ? rangeCount(range) : null
                  const integer = spec?.params?.[param]?.type === 'int'
                  return (
                    <li key={param} className="grid grid-cols-2 items-start gap-2 rounded-md border border-line p-3 md:grid-cols-[minmax(8rem,1.5fr)_repeat(3,minmax(5rem,1fr))_7rem]">
                      <div className="col-span-2 md:col-span-1 md:pt-5">
                        <Checkbox label={<span className="font-mono">{param}</span>} description={spec?.params?.[param]?.description || `Value in the strategy: ${spec?.params?.[param]?.value ?? '—'}`} checked={range.include} onCheckedChange={(include) => setRange(param, { include })} />
                      </div>
                      <Field label="Minimum">
                        <NumberInput aria-label={`Minimum of ${param}`} value={range.min} allowNegative maxDecimals={integer ? 0 : 8} disabled={!range.include} onValueChange={(min) => setRange(param, { min })} />
                      </Field>
                      <Field label="Maximum">
                        <NumberInput aria-label={`Maximum of ${param}`} value={range.max} allowNegative maxDecimals={integer ? 0 : 8} disabled={!range.include} onValueChange={(max) => setRange(param, { max })} />
                      </Field>
                      <Field label="Step">
                        <NumberInput aria-label={`Step of ${param}`} value={range.step} maxDecimals={integer ? 0 : 8} disabled={!range.include} onValueChange={(step) => setRange(param, { step })} />
                      </Field>
                      <p className="text-xs text-muted md:pt-7">{range.include ? (count === null ? 'Incomplete range' : `${formatNumber(count, { decimals: 0 })} values`) : 'Not searched'}</p>
                      {submitted && searchErrors.range?.[param] ? (
                        <p role="alert" className="col-span-2 text-xs text-danger md:col-span-5">
                          {searchErrors.range[param]}
                        </p>
                      ) : null}
                    </li>
                  )
                })}
              </ul>
              {grid !== null ? (
                <p className="text-sm text-fg" role="status">
                  {formatNumber(grid, { decimals: 0 })} parameter sets in the grid.{' '}
                  {grid > maxTrials && maxTrials > 0 ? `More than the trial limit: ${formatNumber(maxTrials, { decimals: 0 })} sets are sampled at random.` : search.method === 'random' ? `Up to ${formatNumber(Math.min(grid, maxTrials), { decimals: 0 })} are sampled at random.` : 'All of them are tried.'}
                </p>
              ) : null}
              {submitted && searchErrors.ranges ? (
                <p role="alert" className="text-xs text-danger">
                  {searchErrors.ranges}
                </p>
              ) : null}
              {Object.values(search.ranges).filter((range) => range.include).length > 3 ? <Callout tone="warning">More than three searched parameters make it easy to fit noise, especially on a short period.</Callout> : null}
            </div>
          )}
        </Card>

        <Card title="Search">
          <div className="grid gap-3 md:grid-cols-2 page-lg:grid-cols-3">
            <Field label="Objective" hint="What the search maximizes on the data it may see.">
              <Select value={search.objective} onValueChange={(objective) => setSearch((current) => ({ ...current, objective }))} options={(Object.keys(OBJECTIVES) as Objective[]).map((value) => ({ value, label: OBJECTIVES[value] }))} />
            </Field>
            <Field label="Method" hint="A grid larger than the trial limit is sampled at random in any case.">
              <Select
                value={search.method}
                onValueChange={(method) => setSearch((current) => ({ ...current, method }))}
                options={[
                  { value: 'grid', label: 'Grid: every combination' },
                  { value: 'random', label: 'Random sample' },
                ]}
              />
            </Field>
            <Field label="Trial limit" error={show(searchErrors.maxTrials)}>
              <NumberInput value={search.maxTrials} maxDecimals={0} onValueChange={(maxTrials) => setSearch((current) => ({ ...current, maxTrials }))} />
            </Field>
            <Field label="Minimum trades" hint={walkForward ? 'Sets with fewer trades in a training part are not ranked in its window.' : 'Sets with fewer in-sample trades are not ranked.'} error={show(searchErrors.minTrades)}>
              <NumberInput value={search.minTrades} maxDecimals={0} onValueChange={(minTrades) => setSearch((current) => ({ ...current, minTrades }))} />
            </Field>
            {search.method === 'random' || (grid !== null && grid > maxTrials) ? (
              <Field label="Random seed" hint="The same seed samples the same sets." error={show(searchErrors.seed)}>
                <NumberInput value={search.seed} maxDecimals={0} onValueChange={(seed) => setSearch((current) => ({ ...current, seed }))} />
              </Field>
            ) : null}
          </div>
        </Card>

        <ValidationFields
          search={search}
          onChange={(patch) => setSearch((current) => ({ ...current, ...patch }))}
          errors={walkForward || submitted ? searchErrors : {}}
          plan={{ plan: planRequest === null ? undefined : plan.data, counting: wanted !== settled || plan.isFetching, error: planRequest === null ? null : plan.error }}
        />

        <Card title="Test conditions">
          <RunConfigFields state={config} onChange={(patch) => setConfig((current) => ({ ...current, ...patch }))} errors={submitted ? { ...configErrors, draft: pendingSymbol } : {}} spec={spec} showParams={false} syntheticOnly={defaults.syntheticOnly} maxDate={today} />
        </Card>
        {submitted && (invalid || pendingSymbol) ? <Callout tone="danger">Some fields need attention before the optimization can start.</Callout> : null}
        {create.error ? <ErrorState compact error={create.error} title="The optimization could not be started" unsure={MAYBE_STARTED} /> : null}
        <div className="flex items-center gap-2">
          <Button type="submit" variant="primary" loading={create.isPending} disabled={specLoading} leftIcon={<PlayIcon size={14} />}>
            Run optimization
          </Button>
          <Button asChild>
            <Link to="/backtests/optimizations">Cancel</Link>
          </Button>
        </div>
      </form>
    </>
  )
}
