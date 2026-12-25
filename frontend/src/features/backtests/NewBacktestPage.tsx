/** The backtest run form: choose a strategy version and the conditions of the test, then start the job. */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useMeta } from '@/app/meta'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Card, ErrorState, Field, Input, PageHeader, PlayIcon, useToast } from '@/ui'

import { useReference } from '../strategies/api'
import { StrategyPicker, usePickedSpec, type PickedStrategy } from '../strategies/StrategyPicker'
import { useBacktest, useBacktestMutations } from './api'
import { DEFAULT_LIMITS, defaultRunConfig, runConfigFrom, toBacktestConfig, validateRunConfig, type RunConfigState, type RunLimits } from './config'
import { RunConfigFields } from './RunConfigFields'

const MAYBE_STARTED = 'The backtest may have been started. Look at the list of backtests before you start it again.'

function positiveInt(text: string | null): number | null {
  const value = Number(text)
  return text !== null && Number.isInteger(value) && value > 0 ? value : null
}

/** Limits and defaults of a run from `GET /quant/reference` and `GET /meta`. */
export function useRunDefaults(): { limits: RunLimits; benchmark: string; syntheticOnly: boolean } {
  const reference = useReference()
  const meta = useMeta()
  return useMemo(() => {
    const limits = reference.data?.limits ?? {}
    const schema = reference.data?.backtest_config_schema as { properties?: { benchmark?: { default?: unknown } } } | undefined
    const benchmark = schema?.properties?.benchmark?.default
    return {
      limits: { maxSymbols: limits.max_symbols ?? DEFAULT_LIMITS.maxSymbols, maxYears: limits.max_backtest_years ?? DEFAULT_LIMITS.maxYears },
      benchmark: typeof benchmark === 'string' ? benchmark : 'SPY',
      syntheticOnly: meta.data?.data_mode === 'synthetic',
    }
  }, [reference.data, meta.data])
}

export function NewBacktestPage() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const fromId = positiveInt(searchParams.get('from'))
  const source = useBacktest(fromId)
  const [picked, setPicked] = useState<PickedStrategy>({ strategyId: positiveInt(searchParams.get('strategy')), version: positiveInt(searchParams.get('version')) })
  const { spec, name: strategyName, loading: specLoading, error: specError } = usePickedSpec(picked)
  const defaults = useRunDefaults()
  const [config, setConfig] = useState<RunConfigState>(() => defaultRunConfig(null))
  const [name, setName] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const { create } = useBacktestMutations()
  const toast = useToast()
  const whenGone = useWhenGone()

  // "Run again": start from the configuration of an earlier backtest, once.
  const copied = useRef(false)
  useEffect(() => {
    if (copied.current || !source.data) return
    copied.current = true
    setPicked({ strategyId: source.data.strategy_id, version: source.data.strategy_version })
    setConfig(runConfigFrom(source.data.config, null))
  }, [source.data])

  // A newly picked strategy brings its universe and resets the overrides (unless a copied run set them).
  const seededFor = useRef<string | null>(null)
  useEffect(() => {
    if (!spec || (fromId !== null && !copied.current && !source.isError)) return
    const key = `${picked.strategyId}:${picked.version ?? 'current'}`
    if (seededFor.current === key) return
    const first = seededFor.current === null
    seededFor.current = key
    if (first && fromId !== null) return
    setConfig((current) => ({ ...current, symbols: Array.isArray(spec.universe) ? [...spec.universe] : [], params: {}, benchmark: first ? defaults.benchmark : current.benchmark }))
  }, [spec, picked, fromId, defaults.benchmark, source.isError])

  const today = new Date().toISOString().slice(0, 10)
  const errors = validateRunConfig(config, defaults.limits)
  const strategyError = picked.strategyId === null ? 'Choose the strategy to test.' : undefined
  const invalid = Object.keys(errors).length > 0 || strategyError !== undefined

  const submit = () => {
    setSubmitted(true)
    if (invalid || picked.strategyId === null) return
    announce(
      create.mutateAsync(
        { strategy_id: picked.strategyId, version: picked.version, config: { ...toBacktestConfig(config), data_mode: defaults.syntheticOnly ? 'market' : config.dataMode }, name: name.trim() },
        { onSuccess: (backtest) => void navigate(`/backtests/${backtest.id}`) },
      ),
      { onError: whenGone((error) => toast.error('The backtest could not be started', error, MAYBE_STARTED)) },
    )
  }

  return (
    <>
      <PageHeader eyebrow={<Link to="/backtests">Backtests</Link>} title="New backtest" description="Replays the strategy over history: decisions at each close fill at the next open, with the costs and account rules below." />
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
            <StrategyPicker value={picked} onChange={setPicked} error={submitted ? strategyError : undefined} />
            {specError ? <ErrorState compact error={specError} title="Could not load the strategy" /> : null}
            <Field label="Name of this run" labelAside="optional" hint="Defaults to the strategy’s name.">
              <Input value={name} maxLength={150} placeholder={strategyName ?? ''} onChange={(event) => setName(event.target.value)} />
            </Field>
          </div>
        </Card>
        <Card title="Test conditions">
          <RunConfigFields state={config} onChange={(patch) => setConfig((current) => ({ ...current, ...patch }))} errors={submitted ? errors : {}} spec={spec} syntheticOnly={defaults.syntheticOnly} maxDate={today} />
        </Card>
        {defaults.syntheticOnly || config.dataMode === 'synthetic' ? <Callout tone="info">This run uses generated (synthetic) prices, not real market history. Results show how the rules behave, not how they would have performed.</Callout> : null}
        {submitted && invalid ? <Callout tone="danger">Some fields need attention before the backtest can start.</Callout> : null}
        {create.error ? <ErrorState compact error={create.error} title="The backtest could not be started" unsure={MAYBE_STARTED} /> : null}
        <div className="flex items-center gap-2">
          <Button type="submit" variant="primary" loading={create.isPending} disabled={specLoading} leftIcon={<PlayIcon size={14} />}>
            Run backtest
          </Button>
          <Button asChild>
            <Link to="/backtests">Cancel</Link>
          </Button>
        </div>
      </form>
    </>
  )
}
