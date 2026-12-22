/** Choose one of the user's strategies and one of its versions (run forms and the bot form). */
import { Field, Select } from '@/ui'

import { useStrategies, useStrategy, useVersions } from './api'
import type { StrategySpec } from './types'

export interface PickedStrategy {
  strategyId: number | null
  /** Null means the current version. */
  version: number | null
}

/** The spec of the picked version, once loaded. */
export function usePickedSpec(picked: PickedStrategy): { spec: StrategySpec | null; name: string | null; currentVersion: number | null; loading: boolean; error: unknown } {
  const strategy = useStrategy(picked.strategyId)
  const versions = useVersions(picked.strategyId, { enabled: picked.version !== null, all: true })
  if (picked.strategyId === null) return { spec: null, name: null, currentVersion: null, loading: false, error: null }
  const current = strategy.data
  if (picked.version === null || picked.version === current?.version) {
    return { spec: (current?.spec as StrategySpec | undefined) ?? null, name: current?.name ?? null, currentVersion: current?.version ?? null, loading: strategy.isPending, error: strategy.error }
  }
  const found = versions.versions.find((item) => item.version === picked.version)
  return { spec: (found?.spec as StrategySpec | undefined) ?? null, name: current?.name ?? null, currentVersion: current?.version ?? null, loading: strategy.isPending || versions.isPending || (!found && versions.hasNextPage && !versions.error), error: strategy.error ?? versions.error }
}

export interface StrategyPickerProps {
  value: PickedStrategy
  onChange: (value: PickedStrategy) => void
  error?: string
  disabled?: boolean
}

export function StrategyPicker({ value, onChange, error, disabled }: StrategyPickerProps) {
  const strategies = useStrategies({ limit: 200 })
  const picked = useStrategy(value.strategyId)
  const versions = useVersions(value.strategyId, { all: true })
  const items = strategies.data?.items ?? []
  // A strategy opened by link may be archived or beyond the first page: keep it selectable.
  const options = [...items.map((item) => ({ value: String(item.id), label: item.name })), ...(picked.data && !items.some((item) => item.id === picked.data.id) ? [{ value: String(picked.data.id), label: picked.data.name }] : [])]
  const currentVersion = picked.data?.version ?? null
  const versionOptions = [
    { value: 'current', label: currentVersion ? `Current (version ${currentVersion})` : 'Current' },
    ...versions.versions.filter((item) => item.version !== currentVersion).map((item) => ({ value: String(item.version), label: `Version ${item.version}${item.note ? ` · ${item.note}` : ''}` })),
  ]
  return (
    <div className="grid gap-3 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <Field label="Strategy" required error={error ?? (strategies.error ? 'The strategy list could not be loaded.' : undefined)} hint={!strategies.isPending && options.length === 0 ? 'You have no strategies yet. Create one from a template first.' : undefined}>
        <Select
          value={value.strategyId === null ? '' : String(value.strategyId)}
          placeholder={strategies.isPending ? 'Loading…' : 'Choose a strategy'}
          disabled={disabled || strategies.isPending}
          options={options}
          onValueChange={(id) => onChange({ strategyId: Number(id), version: null })}
        />
      </Field>
      <Field label="Version" error={versions.error ? 'Not all versions could be loaded.' : undefined}>
        <Select value={value.version === null ? 'current' : String(value.version)} disabled={disabled || value.strategyId === null} options={versionOptions} onValueChange={(version) => onChange({ strategyId: value.strategyId, version: version === 'current' ? null : Number(version) })} />
      </Field>
    </div>
  )
}
