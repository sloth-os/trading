/** The form view of the strategy editor: every block of the spec as labelled controls. */
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { Badge, Button, Card, Checkbox, EmptyState, IconButton, Input, PlusIcon, SegmentedControl, Select, SymbolInput, Textarea, TrashIcon, CloseIcon, keepPlace } from '@/ui'

import { ExpressionInput } from './ExpressionInput'
import { NumberField, SpecField, useIssues, WarningText } from './fields'
import { addSymbol, freeName, IDENTIFIER, indicatorExpr, indicatorSymbol, joinPath, makeIndicator, removeKey, renameKey, setIn } from './spec'
import type { IndicatorDef, ParamSpec, Rebalance, Risk, SignalKey, Sizing, SizingMethod, StrategySpec } from './types'

export type SpecUpdate = (update: (spec: StrategySpec) => StrategySpec) => void

interface SectionProps {
  spec: StrategySpec
  onChange: SpecUpdate
  disabled?: boolean
}

/** Errors that sit on a whole block (a missing or mistyped object), shown at the top of its card. */
function BlockIssues({ path }: { path: string }) {
  const { errors, warnings } = useIssues(path, true)
  if (errors.length === 0 && warnings.length === 0) return null
  return (
    <div data-spec-path={path} tabIndex={-1} className="mb-3 flex flex-col gap-1">
      {errors.map((issue, index) => (
        <p key={index} role="alert" className="text-xs text-danger">
          {issue.message}
        </p>
      ))}
      <WarningText issues={warnings} />
    </div>
  )
}

/** A name field that renames a dictionary key when the user leaves it (typing must not reorder rows). */
function KeyNameInput({ name, taken, onRename, label, disabled }: { name: string; taken: readonly string[]; onRename: (next: string) => void; label: string; disabled?: boolean }) {
  const [draft, setDraft] = useState(name)
  useEffect(() => setDraft(name), [name])
  const clean = draft.trim()
  const problem = clean === name ? null : !IDENTIFIER.test(clean) ? 'Use letters, digits and underscores; start with a letter.' : taken.includes(clean) ? 'This name is already used.' : null
  return (
    <div className="flex flex-col gap-1">
      <Input
        aria-label={label}
        value={draft}
        disabled={disabled}
        aria-invalid={problem ? true : undefined}
        className="font-mono"
        spellCheck={false}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={() => {
          if (problem || clean === name) setDraft(problem ? draft : name)
          else onRename(clean)
        }}
        onKeyDown={(event) => {
          if (event.key === 'Enter') event.currentTarget.blur()
        }}
      />
      {problem ? (
        <p role="alert" className="text-xs text-danger">
          {problem}
        </p>
      ) : null}
    </div>
  )
}

/* ---- General ---- */

function GeneralSection({ spec, onChange, disabled }: SectionProps) {
  return (
    <Card title="General">
      <div className="grid gap-3 md:grid-cols-2">
        <SpecField path="$.name" label="Name">
          <Input value={spec.name ?? ''} disabled={disabled} maxLength={100} onChange={(event) => onChange((current) => ({ ...current, name: event.target.value }))} />
        </SpecField>
        <SpecField path="$.mode" label="Mode" hint={spec.mode === 'rebalance' ? 'Periodic portfolio construction: rank the universe and hold target weights.' : 'Entry and exit rules evaluated per symbol at each bar close.'}>
          <SegmentedControl
            aria-label="Mode"
            value={spec.mode === 'rebalance' ? 'rebalance' : 'signals'}
            onValueChange={(mode) =>
              onChange((current) => ({
                ...current,
                mode,
                ...(mode === 'rebalance' && !current.rebalance ? { rebalance: { schedule: 'monthly', weighting: 'equal' } } : {}),
                ...(mode === 'signals' && !current.signals ? { signals: {} } : {}),
              }))
            }
            options={[
              { value: 'signals', label: 'Signals', disabled },
              { value: 'rebalance', label: 'Rebalance', disabled },
            ]}
          />
        </SpecField>
        <SpecField path="$.description" label="Description" className="md:col-span-2">
          <Textarea value={spec.description ?? ''} disabled={disabled} rows={2} maxLength={2000} onChange={(event) => onChange((current) => ({ ...current, description: event.target.value }))} />
        </SpecField>
      </div>
    </Card>
  )
}

/* ---- Universe ---- */

/** The document without the fixed weight of a symbol. */
function removeWeight(spec: StrategySpec, symbol: string): StrategySpec {
  const weights = spec.rebalance?.weights
  return weights && symbol in weights ? setIn(spec, 'rebalance', 'weights', removeKey(weights, symbol)) : spec
}

function UniverseSection({ spec, onChange, disabled }: SectionProps) {
  const [draft, setDraft] = useState('')
  const universe = Array.isArray(spec.universe) ? spec.universe : []
  // The validator refuses them in every mode and with every weighting.
  const strayWeights = Object.keys(spec.rebalance?.weights ?? {}).filter((symbol) => !universe.includes(symbol))
  const { errors, warnings } = useIssues('$.universe')
  const add = (symbol: string) => {
    onChange((current) => ({ ...current, universe: addSymbol(Array.isArray(current.universe) ? current.universe : [], symbol) }))
    setDraft('')
  }
  return (
    <Card title="Universe" description="The symbols the strategy trades by default (1 to 50). A backtest or a bot may override them.">
      <div data-spec-path="$.universe" className="flex flex-col gap-3">
        {universe.length === 0 ? (
          <p className="text-sm text-muted">No symbols yet. Add at least one.</p>
        ) : (
          <ul aria-label="Universe symbols" className="flex flex-wrap gap-1.5">
            {universe.map((symbol, index) => (
              <li key={`${symbol}-${index}`}>
                <Badge className="gap-1 py-0.5 pr-0.5 font-mono">
                  {symbol}
                  <button
                    ref={keepPlace}
                    type="button"
                    disabled={disabled}
                    aria-label={`Remove ${symbol}`}
                    className="rounded p-0.5 text-muted hover:bg-surface hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
                    onClick={() => onChange((current) => ({ ...removeWeight(current, symbol), universe: (current.universe ?? []).filter((_, position) => position !== index) }))}
                  >
                    <CloseIcon size={12} />
                  </button>
                </Badge>
              </li>
            ))}
          </ul>
        )}
        <form
          className="flex max-w-md items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            event.stopPropagation()
            if (draft.trim()) add(draft)
          }}
        >
          <div className="min-w-0 flex-1">
            <SymbolInput aria-label="Add a symbol" placeholder="Add a symbol" value={draft} onValueChange={setDraft} onSelect={(hit) => add(hit.symbol)} several disabled={disabled} />
          </div>
          <Button type="submit" disabled={disabled || draft.trim() === ''} leftIcon={<PlusIcon size={14} />}>
            Add
          </Button>
        </form>
        {errors.map((issue, index) => (
          <p key={index} role="alert" className="text-xs text-danger">
            {issue.message}
          </p>
        ))}
        <WarningText issues={warnings} />
        {strayWeights.map((symbol) => (
          <div key={symbol} data-spec-path={joinPath('rebalance', 'weights', symbol)} className="flex flex-wrap items-center gap-2">
            <p className="text-xs text-danger">
              <span className="font-mono">{symbol}</span> has a fixed weight, but is not in the universe.
            </p>
            <Button ref={keepPlace} size="sm" disabled={disabled} aria-label={`Remove the weight of ${symbol}`} onClick={() => onChange((current) => removeWeight(current, symbol))}>
              Remove the weight
            </Button>
          </div>
        ))}
      </div>
    </Card>
  )
}

/* ---- Parameters ---- */

/** Where the button that removes a row stands: at the end of the first line, in a narrow row in its upper corner. */
const REMOVE_PLACE = 'absolute top-0 right-1 @min-[40rem]:static @min-[40rem]:flex @min-[40rem]:items-start @min-[40rem]:justify-end @min-[40rem]:pt-5'

function ParamsSection({ spec, onChange, disabled }: SectionProps) {
  const params = spec.params && typeof spec.params === 'object' ? spec.params : {}
  const names = Object.keys(params)
  const patch = (name: string, change: Partial<ParamSpec>) => onChange((current) => ({ ...current, params: { ...current.params, [name]: { ...(current.params?.[name] ?? { value: 0 }), ...change } } }))
  return (
    <Card
      title="Parameters"
      description="Named numbers usable in every expression. A minimum, maximum and step give the optimizer a search range."
      actions={
        <Button size="sm" disabled={disabled} leftIcon={<PlusIcon size={14} />} onClick={() => onChange((current) => ({ ...current, params: { ...current.params, [freeName(Object.keys(current.params ?? {}), 'param')]: { value: 10, type: 'int' } } }))}>
          Add parameter
        </Button>
      }
    >
      <BlockIssues path="$.params" />
      {names.length === 0 ? (
        <EmptyState compact title="No parameters" description="Add one to name a number such as a moving-average length, then use the name in expressions." />
      ) : (
        <ul className="@container flex flex-col gap-3">
          {names.map((name, index) => {
            const param = params[name] ?? { value: 0 }
            const base = joinPath('params', name)
            const integer = param.type === 'int'
            return (
              <li key={index} className="relative grid grid-cols-2 gap-2 rounded-md border border-line p-3 @min-[40rem]:grid-cols-[minmax(7rem,1.2fr)_7rem_repeat(4,minmax(4.5rem,1fr))_auto]" aria-label={`Parameter ${name}`}>
                <SpecField path={base} exact label="Name">
                  <KeyNameInput name={name} label={`Name of parameter ${name}`} taken={names} disabled={disabled} onRename={(next) => onChange((current) => ({ ...current, params: renameKey(current.params ?? {}, name, next) }))} />
                </SpecField>
                <SpecField path={`${base}.type`} label="Type">
                  <Select
                    value={integer ? 'int' : 'float'}
                    disabled={disabled}
                    onValueChange={(type) => patch(name, { type })}
                    options={[
                      { value: 'int', label: 'Integer' },
                      { value: 'float', label: 'Decimal' },
                    ]}
                  />
                </SpecField>
                <SpecField path={`${base}.value`} label="Value">
                  <NumberField value={param.value} integer={integer} allowNegative disabled={disabled} onChange={(value) => patch(name, { value })} />
                </SpecField>
                <SpecField path={`${base}.min`} label="Minimum">
                  <NumberField value={param.min} integer={integer} allowNegative disabled={disabled} onChange={(min) => patch(name, { min })} />
                </SpecField>
                <SpecField path={`${base}.max`} label="Maximum">
                  <NumberField value={param.max} integer={integer} allowNegative disabled={disabled} onChange={(max) => patch(name, { max })} />
                </SpecField>
                <SpecField path={`${base}.step`} label="Step">
                  <NumberField value={param.step} integer={integer} disabled={disabled} onChange={(step) => patch(name, { step })} />
                </SpecField>
                <div className={REMOVE_PLACE}>
                  <IconButton ref={keepPlace} label={`Remove parameter ${name}`} icon={<TrashIcon size={14} />} variant="ghost" disabled={disabled} onClick={() => onChange((current) => ({ ...current, params: removeKey(current.params ?? {}, name) }))} />
                </div>
                <SpecField path={`${base}.description`} label="Description" className="col-span-2 @min-[40rem]:col-span-7">
                  <Input value={param.description ?? ''} disabled={disabled} maxLength={300} onChange={(event) => patch(name, { description: event.target.value })} />
                </SpecField>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

/* ---- Indicators ---- */

function IndicatorsSection({ spec, onChange, disabled }: SectionProps) {
  const indicators = spec.indicators && typeof spec.indicators === 'object' ? spec.indicators : {}
  const names = Object.keys(indicators)
  const plots = Array.isArray(spec.plots) ? spec.plots : []
  const setIndicator = (name: string, value: string | IndicatorDef) => onChange((current) => ({ ...current, indicators: { ...current.indicators, [name]: value } }))
  return (
    <Card
      title="Indicators"
      description="Named series computed on every traded symbol, or on one fixed symbol (a market filter). Later indicators may use earlier ones."
      actions={
        <Button size="sm" disabled={disabled} leftIcon={<PlusIcon size={14} />} onClick={() => onChange((current) => ({ ...current, indicators: { ...current.indicators, [freeName(Object.keys(current.indicators ?? {}), 'indicator')]: 'sma(close, 20)' } }))}>
          Add indicator
        </Button>
      }
    >
      <BlockIssues path="$.indicators" />
      <BlockIssues path="$.plots" />
      {names.length === 0 ? (
        <EmptyState compact title="No indicators" description="Indicators are optional: rules may call the functions of the catalog directly. Naming a series makes rules easier to read and lets you plot it." />
      ) : (
        <ul className="@container flex flex-col gap-3">
          {names.map((name, index) => {
            const value = indicators[name]
            const base = joinPath('indicators', name)
            return (
              <li key={index} className="relative grid grid-cols-2 gap-2 rounded-md border border-line p-3 @min-[40rem]:grid-cols-[minmax(7rem,1fr)_minmax(0,3fr)_8rem_auto_auto]" aria-label={`Indicator ${name}`}>
                <SpecField path={`${base}.__name`} label="Name">
                  <KeyNameInput
                    name={name}
                    label={`Name of indicator ${name}`}
                    taken={names}
                    disabled={disabled}
                    onRename={(next) => onChange((current) => ({ ...current, indicators: renameKey(current.indicators ?? {}, name, next), plots: (current.plots ?? []).map((plot) => (plot === name ? next : plot)) }))}
                  />
                </SpecField>
                <SpecField path={base} label="Expression" className="col-span-2 @min-[40rem]:col-span-1">
                  <ExpressionInput value={indicatorExpr(value)} disabled={disabled} onValueChange={(expr) => setIndicator(name, makeIndicator(expr, indicatorSymbol(value)))} />
                </SpecField>
                <div>
                  <label className="mb-1 block text-xs font-medium text-fg" htmlFor={`indicator-symbol-${index}`}>
                    Fixed symbol
                  </label>
                  <Input
                    id={`indicator-symbol-${index}`}
                    value={indicatorSymbol(value)}
                    disabled={disabled}
                    placeholder="Each symbol"
                    className="font-mono uppercase"
                    onChange={(event) => setIndicator(name, makeIndicator(indicatorExpr(value), event.target.value))}
                  />
                </div>
                <div className="flex items-start pt-6">
                  <Checkbox
                    label="Plot"
                    checked={plots.includes(name)}
                    disabled={disabled}
                    onCheckedChange={(checked) => onChange((current) => ({ ...current, plots: checked ? [...(current.plots ?? []).filter((plot) => plot !== name), name] : (current.plots ?? []).filter((plot) => plot !== name) }))}
                  />
                </div>
                <div className={REMOVE_PLACE}>
                  <IconButton
                    ref={keepPlace}
                    label={`Remove indicator ${name}`}
                    icon={<TrashIcon size={14} />}
                    variant="ghost"
                    disabled={disabled}
                    onClick={() => onChange((current) => ({ ...current, indicators: removeKey(current.indicators ?? {}, name), plots: (current.plots ?? []).filter((plot) => plot !== name) }))}
                  />
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

/* ---- Rules ---- */

const SIGNAL_FIELDS: { key: SignalKey; label: string; hint: string }[] = [
  { key: 'long_entry', label: 'Long entry', hint: 'Buy when this is true at the close; the order fills at the next open.' },
  { key: 'long_exit', label: 'Long exit', hint: 'Close a long position when this is true.' },
  { key: 'short_entry', label: 'Short entry', hint: 'Sell short when this is true (needs a margin account that allows shorting).' },
  { key: 'short_exit', label: 'Short exit', hint: 'Cover a short position when this is true.' },
  { key: 'rank_by', label: 'Rank candidates by', hint: 'A number; the highest values enter first when more symbols signal than positions are free.' },
]

function SignalsSection({ spec, onChange, disabled }: SectionProps) {
  const signals = spec.signals ?? {}
  return (
    <Card title="Entry and exit rules" description="Boolean expressions evaluated per symbol at each bar close. Leave a rule empty to not use it.">
      <BlockIssues path="$.signals" />
      <div className="grid gap-3 page-lg:grid-cols-2">
        {SIGNAL_FIELDS.map((field) => (
          <SpecField key={field.key} path={joinPath('signals', field.key)} label={field.label} hint={field.hint} className={field.key === 'rank_by' ? 'page-lg:col-span-2' : undefined}>
            <ExpressionInput value={signals[field.key] ?? ''} disabled={disabled} placeholder="Not used" onValueChange={(text) => onChange((current) => setIn(current, 'signals', field.key, text === '' ? null : text))} />
          </SpecField>
        ))}
      </div>
    </Card>
  )
}

function RebalanceSection({ spec, onChange, disabled }: SectionProps) {
  const rebalance: Rebalance = spec.rebalance ?? {}
  const set = (key: keyof Rebalance, value: unknown) => onChange((current) => setIn(current, 'rebalance', key, value))
  const universe = Array.isArray(spec.universe) ? spec.universe : []
  const weights = rebalance.weights ?? {}
  return (
    <Card title="Rebalance" description="On each rebalance bar the universe is filtered and ranked, target weights are computed and orders bring the holdings to them. Long only.">
      <BlockIssues path="$.rebalance" />
      <div className="grid gap-3 md:grid-cols-2 page-lg:grid-cols-4">
        <SpecField path="$.rebalance.schedule" label="Schedule">
          <Select
            value={rebalance.schedule ?? 'monthly'}
            disabled={disabled}
            onValueChange={(schedule) => set('schedule', schedule)}
            options={[
              { value: 'daily', label: 'Daily' },
              { value: 'weekly', label: 'Weekly' },
              { value: 'monthly', label: 'Monthly' },
              { value: 'quarterly', label: 'Quarterly' },
              { value: 'every_n_bars', label: 'Every n bars' },
            ]}
          />
        </SpecField>
        {rebalance.schedule === 'every_n_bars' ? (
          <SpecField path="$.rebalance.every_n_bars" label="Bars between rebalances">
            <NumberField integer value={rebalance.every_n_bars} disabled={disabled} onChange={(value) => set('every_n_bars', value)} />
          </SpecField>
        ) : null}
        <SpecField path="$.rebalance.top_n" label="Hold the top" hint="Number of symbols kept; empty keeps all eligible.">
          <NumberField integer value={rebalance.top_n} disabled={disabled} placeholder="All" onChange={(value) => set('top_n', value)} />
        </SpecField>
        <SpecField path="$.rebalance.rank_order" label="Rank order">
          <Select
            value={rebalance.rank_order ?? 'desc'}
            disabled={disabled}
            onValueChange={(order) => set('rank_order', order)}
            options={[
              { value: 'desc', label: 'Highest first' },
              { value: 'asc', label: 'Lowest first' },
            ]}
          />
        </SpecField>
        <SpecField path="$.rebalance.filter" label="Filter" hint="Only symbols where this is true are eligible." className="md:col-span-2">
          <ExpressionInput value={rebalance.filter ?? ''} disabled={disabled} placeholder="All symbols" onValueChange={(text) => set('filter', text === '' ? null : text)} />
        </SpecField>
        <SpecField path="$.rebalance.rank_by" label="Rank by" className="md:col-span-2">
          <ExpressionInput value={rebalance.rank_by ?? ''} disabled={disabled} placeholder="Universe order" onValueChange={(text) => set('rank_by', text === '' ? null : text)} />
        </SpecField>
        <SpecField path="$.rebalance.weighting" label="Weighting">
          <Select
            value={rebalance.weighting ?? 'equal'}
            disabled={disabled}
            onValueChange={(weighting) => set('weighting', weighting)}
            options={[
              { value: 'equal', label: 'Equal' },
              { value: 'inverse_volatility', label: 'Inverse volatility' },
              { value: 'score', label: 'Proportional to rank value' },
              { value: 'fixed', label: 'Fixed weights' },
            ]}
          />
        </SpecField>
        {rebalance.weighting === 'inverse_volatility' ? (
          <SpecField path="$.rebalance.vol_window" label="Volatility window" hint="Bars of daily returns.">
            <NumberField integer value={rebalance.vol_window ?? 60} disabled={disabled} onChange={(value) => set('vol_window', value ?? undefined)} />
          </SpecField>
        ) : null}
        <SpecField path="$.rebalance.max_weight" label="Maximum weight">
          <NumberField percent value={rebalance.max_weight ?? 1} disabled={disabled} onChange={(value) => set('max_weight', value ?? undefined)} />
        </SpecField>
        <SpecField path="$.rebalance.cash_buffer" label="Cash buffer">
          <NumberField percent value={rebalance.cash_buffer ?? 0.02} disabled={disabled} onChange={(value) => set('cash_buffer', value ?? undefined)} />
        </SpecField>
        <SpecField path="$.rebalance.drift_threshold" label="Drift threshold" hint="No trades while every weight is this close to its target.">
          <NumberField percent value={rebalance.drift_threshold ?? 0} disabled={disabled} onChange={(value) => set('drift_threshold', value ?? undefined)} />
        </SpecField>
        <SpecField path="$.rebalance.fallback_symbol" label="Fallback symbol" hint="Receives any unallocated weight.">
          <Input value={rebalance.fallback_symbol ?? ''} disabled={disabled} placeholder="Cash" className="font-mono uppercase" onChange={(event) => set('fallback_symbol', event.target.value.trim() === '' ? null : event.target.value.trim().toUpperCase())} />
        </SpecField>
      </div>
      {rebalance.weighting === 'fixed' ? (
        <fieldset data-spec-path="$.rebalance.weights" className="mt-4">
          <legend className="mb-2 text-xs font-medium text-fg">Fixed weights</legend>
          {universe.length === 0 ? (
            <p className="text-sm text-muted">Add symbols to the universe to give them weights.</p>
          ) : (
            <div className="grid grid-cols-2 gap-2 page-md:grid-cols-4">
              {universe.map((symbol) => (
                <SpecField key={symbol} path={joinPath('rebalance', 'weights', symbol)} label={<span className="font-mono">{symbol}</span>}>
                  <NumberField
                    percent
                    value={weights[symbol]}
                    disabled={disabled}
                    onChange={(value) =>
                      onChange((current) => {
                        const next = { ...current.rebalance?.weights }
                        if (value === null) delete next[symbol]
                        else next[symbol] = value
                        return setIn(current, 'rebalance', 'weights', next)
                      })
                    }
                  />
                </SpecField>
              ))}
            </div>
          )}
        </fieldset>
      ) : null}
    </Card>
  )
}

/* ---- Sizing and risk ---- */

/** What the value of each sizing method means, its unit and the value a method begins with. */
const SIZING_VALUE: Record<SizingMethod, { label: string; hint: string; unit: 'share' | 'amount' | 'quantity'; start: number }> = {
  percent_equity: { label: 'Share of equity per position', hint: 'Each new position is sized to this share of the account equity.', unit: 'share', start: 0.1 },
  fixed_notional: { label: 'Amount per position', hint: 'Each new position is bought for this amount of the account currency.', unit: 'amount', start: 10_000 },
  fixed_qty: { label: 'Quantity per position', hint: 'Each new position has this many shares.', unit: 'quantity', start: 10 },
  risk_based: { label: 'Fallback share of equity', hint: 'Used when no stop distance is available.', unit: 'share', start: 0.1 },
}

function SizingSection({ spec, onChange, disabled }: SectionProps) {
  const sizing: Sizing = spec.sizing ?? {}
  const method = sizing.method ?? 'percent_equity'
  const set = (key: keyof Sizing, value: unknown) => onChange((current) => setIn(current, 'sizing', key, value))
  const meta = SIZING_VALUE[method] ?? SIZING_VALUE.percent_equity
  // A share of 25% must not become an amount of $0.25: with another unit a method begins with its own value, or with
  // the one it had when it was chosen before.
  const values = useRef<Partial<Record<(typeof meta)['unit'], number>>>({})
  const setMethod = (next: SizingMethod) => {
    const { unit, start } = SIZING_VALUE[next]
    values.current[meta.unit] = sizing.value
    const value = unit === meta.unit ? sizing.value : (values.current[unit] ?? start)
    onChange((current) => ({ ...current, sizing: { ...current.sizing, method: next, value } }))
  }
  return (
    <Card title="Sizing" description="How large each position is and how many may be open at once.">
      <BlockIssues path="$.sizing" />
      <div className="grid gap-3 md:grid-cols-2 page-lg:grid-cols-4">
        <SpecField path="$.sizing.method" label="Method">
          <Select
            value={method}
            disabled={disabled}
            onValueChange={setMethod}
            options={[
              { value: 'percent_equity', label: 'Percent of equity' },
              { value: 'fixed_notional', label: 'Fixed amount' },
              { value: 'fixed_qty', label: 'Fixed quantity' },
              { value: 'risk_based', label: 'Risk based' },
            ]}
          />
        </SpecField>
        <SpecField path="$.sizing.value" label={meta.label} hint={meta.hint}>
          <NumberField percent={meta.unit === 'share'} value={sizing.value ?? 0.1} disabled={disabled} onChange={(value) => set('value', value ?? meta.start)} />
        </SpecField>
        {method === 'risk_based' ? (
          <SpecField path="$.sizing.risk_pct" label="Risk per trade" hint="Share of equity lost if the stop is hit; the size is this divided by the stop distance.">
            <NumberField percent value={sizing.risk_pct} disabled={disabled} onChange={(value) => set('risk_pct', value)} />
          </SpecField>
        ) : null}
        <SpecField path="$.sizing.max_positions" label="Maximum positions">
          <NumberField integer value={sizing.max_positions ?? 5} disabled={disabled} onChange={(value) => set('max_positions', value ?? undefined)} />
        </SpecField>
        <SpecField path="$.sizing.max_position_pct" label="Cap per position" hint="Largest share of equity one position may take; empty for no cap.">
          <NumberField percent value={sizing.max_position_pct} disabled={disabled} placeholder="No cap" onChange={(value) => set('max_position_pct', value)} />
        </SpecField>
      </div>
    </Card>
  )
}

const RISK_FIELDS: { key: keyof Risk; label: string; hint: string; percent?: boolean; integer?: boolean }[] = [
  { key: 'stop_loss_pct', label: 'Stop loss', hint: 'Exit when the price moves this far against the entry.', percent: true },
  { key: 'take_profit_pct', label: 'Take profit', hint: 'Exit when the price moves this far in favor.', percent: true },
  { key: 'trailing_stop_pct', label: 'Trailing stop', hint: 'Exit after a retreat of this size from the best price since entry.', percent: true },
  { key: 'atr_stop_multiple', label: 'ATR stop multiple', hint: 'Stop distance as a multiple of the average true range at entry.' },
  { key: 'atr_period', label: 'ATR period', hint: 'Bars used for the average true range.', integer: true },
  { key: 'max_holding_bars', label: 'Time stop', hint: 'Close a position after this many bars.', integer: true },
  { key: 'max_drawdown_stop_pct', label: 'Drawdown stop', hint: 'Flatten everything and halt when equity falls this far from its peak.', percent: true },
]

function RiskSection({ spec, onChange, disabled }: SectionProps) {
  const risk: Risk = spec.risk ?? {}
  return (
    <Card title="Risk" description="Protective exits attached to every entry, and a strategy-level stop. Leave a field empty to not use it.">
      <BlockIssues path="$.risk" />
      <div className="grid gap-3 md:grid-cols-2 page-lg:grid-cols-4">
        {RISK_FIELDS.map((field) => (
          <SpecField key={field.key} path={joinPath('risk', field.key)} label={field.label} hint={field.hint}>
            <NumberField
              value={risk[field.key]}
              percent={field.percent}
              integer={field.integer}
              disabled={disabled}
              placeholder={field.key === 'atr_period' ? '14' : 'Not used'}
              onChange={(value) => onChange((current) => setIn(current, 'risk', field.key, value === null ? (field.key === 'atr_period' ? undefined : null) : value))}
            />
          </SpecField>
        ))}
      </div>
    </Card>
  )
}

export interface SpecFormProps extends SectionProps {
  /** Shown above the sections (the banner while the JSON text does not parse). */
  notice?: ReactNode
}

export function SpecForm({ spec, onChange, disabled, notice }: SpecFormProps) {
  const section = { spec, onChange, disabled }
  return (
    <div className="flex flex-col gap-4">
      {notice}
      <BlockIssues path="$" />
      <GeneralSection {...section} />
      <UniverseSection {...section} />
      <ParamsSection {...section} />
      <IndicatorsSection {...section} />
      {spec.mode === 'rebalance' ? <RebalanceSection {...section} /> : <SignalsSection {...section} />}
      <SizingSection {...section} />
      <RiskSection {...section} />
    </div>
  )
}
