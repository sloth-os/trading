/** The fields of a run configuration: symbols, period, capital, account kind, costs, benchmark, data. */
import { useState } from 'react'

import { Badge, Button, Checkbox, CloseIcon, DateInput, Field, Input, NumberInput, PlusIcon, SegmentedControl, Select, Switch, SymbolInput } from '@/ui'

import type { CommissionKind, RulesState } from '../simulator/rules'
import type { StrategySpec } from '../strategies/types'
import type { RunConfigErrors, RunConfigState } from './config'

export interface RunConfigFieldsProps {
  state: RunConfigState
  onChange: (patch: Partial<RunConfigState>) => void
  errors: RunConfigErrors
  /** The spec being run: its universe is the default symbol list and its parameters can be overridden. */
  spec: StrategySpec | null
  /** Show parameter overrides (a backtest); an optimization searches ranges instead. */
  showParams?: boolean
  /** The installation runs on generated data only. */
  syntheticOnly?: boolean
  maxDate?: string
}

const COMMISSION_LABEL: Record<CommissionKind, string> = { none: 'No commission', per_share: 'Per share', percent: 'Percent of order value', flat: 'Flat per order' }

export function RunConfigFields({ state, onChange, errors, spec, showParams = true, syntheticOnly = false, maxDate }: RunConfigFieldsProps) {
  const [draft, setDraft] = useState('')
  const add = (symbol: string) => {
    const clean = symbol.trim().toUpperCase()
    if (clean !== '' && !state.symbols.includes(clean)) onChange({ symbols: [...state.symbols, clean] })
    setDraft('')
  }
  const setRules = (patch: Partial<RulesState>) => onChange({ rules: { ...state.rules, ...patch } })
  const universe = Array.isArray(spec?.universe) ? spec.universe : []
  const sameAsUniverse = universe.length === state.symbols.length && universe.every((symbol, index) => state.symbols[index] === symbol)
  const params = Object.entries(spec?.params ?? {})

  return (
    <div className="flex flex-col gap-5">
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-semibold text-fg">Symbols</legend>
        {state.symbols.length === 0 ? (
          <p className="text-sm text-muted">No symbols. Add at least one.</p>
        ) : (
          <ul aria-label="Symbols to test" className="flex flex-wrap gap-1.5">
            {state.symbols.map((symbol) => (
              <li key={symbol}>
                <Badge className="gap-1 py-0.5 pr-0.5 font-mono">
                  {symbol}
                  <button type="button" aria-label={`Remove ${symbol}`} className="rounded p-0.5 text-muted hover:bg-surface hover:text-fg focus-visible:outline-2 focus-visible:outline-accent" onClick={() => onChange({ symbols: state.symbols.filter((item) => item !== symbol) })}>
                    <CloseIcon size={12} />
                  </button>
                </Badge>
              </li>
            ))}
          </ul>
        )}
        <div className="flex max-w-lg flex-wrap items-end gap-2">
          <div className="min-w-40 flex-1">
            <SymbolInput
              aria-label="Add a symbol"
              placeholder="Add a symbol"
              value={draft}
              onValueChange={setDraft}
              onSelect={(hit) => add(hit.symbol)}
              clearOnSelect
            />
          </div>
          <Button type="button" disabled={draft.trim() === ''} leftIcon={<PlusIcon size={14} />} onClick={() => add(draft)}>
            Add
          </Button>
          {universe.length > 0 && !sameAsUniverse ? (
            <Button type="button" variant="ghost" onClick={() => onChange({ symbols: [...universe] })}>
              Use the strategy’s universe
            </Button>
          ) : null}
        </div>
        {errors.symbols ? (
          <p role="alert" className="text-xs text-danger">
            {errors.symbols}
          </p>
        ) : null}
      </fieldset>

      <fieldset>
        <legend className="mb-2 text-sm font-semibold text-fg">Period and capital</legend>
        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-4">
          <Field label="Start" required error={errors.start}>
            <DateInput value={state.start} max={maxDate} onValueChange={(start) => onChange({ start })} />
          </Field>
          <Field label="End" hint="Empty: up to the latest bar." error={errors.end}>
            <DateInput value={state.end} max={maxDate} onValueChange={(end) => onChange({ end })} />
          </Field>
          <Field label="Starting capital" required error={errors.initialCapital}>
            <NumberInput value={state.initialCapital} maxDecimals={2} prefix="$" onValueChange={(initialCapital) => onChange({ initialCapital })} />
          </Field>
          <Field label="Account kind" hint={state.accountKind === 'margin' ? 'Leverage and short selling are possible.' : 'No borrowing: buys are limited to cash.'}>
            <SegmentedControl
              aria-label="Account kind"
              value={state.accountKind}
              onValueChange={(accountKind) => onChange({ accountKind })}
              options={[
                { value: 'cash', label: 'Cash' },
                { value: 'margin', label: 'Margin' },
              ]}
            />
          </Field>
        </div>
      </fieldset>

      <fieldset>
        <legend className="mb-2 text-sm font-semibold text-fg">Benchmark and data</legend>
        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-4">
          <Field label="Benchmark" hint="Bought and held with dividends reinvested. Empty for none." error={errors.benchmark}>
            <Input value={state.benchmark} className="font-mono uppercase" placeholder="None" onChange={(event) => onChange({ benchmark: event.target.value })} />
          </Field>
          <Field label="Risk-free rate" hint="Annual, used by Sharpe and Sortino." error={errors.riskFreePct}>
            <NumberInput value={state.riskFreePct} allowNegative maxDecimals={3} suffix="%" onValueChange={(riskFreePct) => onChange({ riskFreePct })} />
          </Field>
          <Field label="Market data" hint={syntheticOnly ? 'This installation runs on generated data.' : state.dataMode === 'synthetic' ? 'Generated prices (SYN- symbols): for trying things out.' : 'Historical prices from the data provider.'}>
            <Select
              value={syntheticOnly ? 'synthetic' : state.dataMode}
              disabled={syntheticOnly}
              onValueChange={(dataMode) => onChange({ dataMode })}
              options={[
                { value: 'market', label: 'Market data' },
                { value: 'synthetic', label: 'Synthetic data' },
              ]}
            />
          </Field>
        </div>
      </fieldset>

      <fieldset>
        <legend className="mb-2 text-sm font-semibold text-fg">Costs and trading rules</legend>
        <Switch label="Customize costs and rules" description="Off: the simulator’s defaults (no commission, 1 basis point of slippage, fractional shares, no shorting)." checked={state.customRules} onCheckedChange={(customRules) => onChange({ customRules })} />
        {state.customRules ? (
          <div className="mt-3 grid gap-3 md:grid-cols-2 lg:grid-cols-4">
            <Field label="Commission">
              <Select value={state.rules.commissionKind} onValueChange={(commissionKind) => setRules({ commissionKind })} options={(Object.keys(COMMISSION_LABEL) as CommissionKind[]).map((value) => ({ value, label: COMMISSION_LABEL[value] }))} />
            </Field>
            {state.rules.commissionKind !== 'none' ? (
              <>
                <Field label={state.rules.commissionKind === 'percent' ? 'Rate' : state.rules.commissionKind === 'per_share' ? 'Per share' : 'Per order'}>
                  <NumberInput value={state.rules.commissionRate} maxDecimals={4} prefix={state.rules.commissionKind === 'percent' ? undefined : '$'} suffix={state.rules.commissionKind === 'percent' ? '%' : undefined} onValueChange={(commissionRate) => setRules({ commissionRate })} />
                </Field>
                <Field label="Minimum per order">
                  <NumberInput value={state.rules.commissionMinimum} maxDecimals={2} prefix="$" onValueChange={(commissionMinimum) => setRules({ commissionMinimum })} />
                </Field>
              </>
            ) : null}
            <Field label="Slippage" hint="Basis points against every fill.">
              <NumberInput value={state.rules.slippageBps} maxDecimals={2} suffix="bps" onValueChange={(slippageBps) => setRules({ slippageBps })} />
            </Field>
            <Field label="Spread" hint="Basis points between bid and ask.">
              <NumberInput value={state.rules.spreadBps} maxDecimals={2} suffix="bps" onValueChange={(spreadBps) => setRules({ spreadBps })} />
            </Field>
            <div className="flex flex-col gap-2 md:col-span-2 lg:col-span-4">
              <Checkbox label="Allow fractional shares" checked={state.rules.allowFractional} onCheckedChange={(allowFractional) => setRules({ allowFractional })} />
              <Checkbox label="Allow short selling" description={state.accountKind === 'margin' ? undefined : 'Needs a margin account.'} disabled={state.accountKind !== 'margin'} checked={state.accountKind === 'margin' && state.rules.allowShort} onCheckedChange={(allowShort) => setRules({ allowShort })} />
              <Checkbox label="Limit fills to a share of the bar’s volume" checked={state.rules.liquidityGuard} onCheckedChange={(liquidityGuard) => setRules({ liquidityGuard })} />
            </div>
          </div>
        ) : null}
      </fieldset>

      {showParams && params.length > 0 ? (
        <fieldset>
          <legend className="mb-2 text-sm font-semibold text-fg">Parameters</legend>
          <p className="mb-2 text-xs text-muted">Leave a field empty to use the strategy’s value.</p>
          <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-4">
            {params.map(([name, param]) => (
              <Field key={name} label={<span className="font-mono">{name}</span>} hint={param?.description || undefined}>
                <NumberInput
                  value={state.params[name] ?? ''}
                  allowNegative
                  maxDecimals={param?.type === 'int' ? 0 : 8}
                  placeholder={String(param?.value ?? '')}
                  onValueChange={(text) => onChange({ params: { ...state.params, [name]: text } })}
                />
              </Field>
            ))}
          </div>
          {errors.params ? (
            <p role="alert" className="mt-1 text-xs text-danger">
              {errors.params}
            </p>
          ) : null}
        </fieldset>
      ) : null}
    </div>
  )
}
