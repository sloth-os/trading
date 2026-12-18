/** Provider and model choice for a thread, an analysis or an agent. "Default" follows the resolution order. */
import { Link } from 'react-router'

import { Badge, Field, Input, Select } from '@/ui'

import { useProviders, type Provider } from './api'

export const DEMO_LABEL = 'Demo model (not an LLM)'

/** How the provider that would answer is named in the interface. */
export function providerLabel(provider: Pick<Provider, 'name' | 'demo' | 'system'>): string {
  if (provider.demo) return DEMO_LABEL
  return provider.system ? `${provider.name} (shared)` : provider.name
}

/** The provider a call without an explicit choice resolves to: the user's default, a shared default, the demo. */
export function resolveDefaultProvider(providers: readonly Provider[]): Provider | null {
  const usable = providers.filter((provider) => provider.enabled)
  return usable.find((provider) => provider.is_default && !provider.system) ?? usable.find((provider) => provider.system && !provider.demo && provider.is_default) ?? usable.find((provider) => provider.system && !provider.demo) ?? usable.find((provider) => provider.demo) ?? null
}

export interface ProviderChoice {
  providerId: number | null
  model: string
}

export function ProviderPicker({ value, onChange, disabled, compact }: { value: ProviderChoice; onChange: (choice: ProviderChoice) => void; disabled?: boolean; compact?: boolean }) {
  const providers = useProviders()
  const list = (providers.data ?? []).filter((provider) => provider.enabled || provider.id === value.providerId)
  const fallback = resolveDefaultProvider(list)
  const selected = value.providerId === null ? fallback : (list.find((provider) => provider.id === value.providerId) ?? null)
  const options = [
    { value: '', label: fallback ? `Default: ${providerLabel(fallback)}` : 'Default provider' },
    ...list.map((provider) => ({ value: String(provider.id), label: providerLabel(provider) })),
  ]
  const models = selected?.models ?? []
  const listId = `provider-models-${value.providerId ?? 'default'}`
  return (
    <div className={compact ? 'flex flex-col gap-3' : 'grid gap-4 sm:grid-cols-2'}>
      <Field
        label="Model provider"
        hint={
          selected?.demo ? (
            <span className="inline-flex flex-wrap items-center gap-1.5">
              <Badge tone="warning">Demo</Badge> Scripted answers, not a model.{' '}
              <Link to="/settings/providers" className="text-accent-text hover:underline">
                Connect your own model
              </Link>
            </span>
          ) : (
            'Prompts and the data they contain are sent to this endpoint.'
          )
        }
      >
        <Select value={value.providerId === null ? '' : String(value.providerId)} onValueChange={(next) => onChange({ providerId: next === '' ? null : Number(next), model: '' })} options={options} disabled={disabled || providers.isPending} />
      </Field>
      <Field label="Model" hint={selected?.demo ? 'The demo has a single scripted model.' : `Leave empty to use the provider’s default${selected?.default_model ? ` (${selected.default_model})` : ''}.`}>
        <Input value={value.model} onChange={(event) => onChange({ ...value, model: event.target.value })} placeholder={selected?.default_model || 'Provider default'} list={models.length > 0 ? listId : undefined} disabled={disabled || selected?.demo === true} autoComplete="off" spellCheck={false} />
      </Field>
      {models.length > 0 ? (
        <datalist id={listId}>
          {models.map((model) => (
            <option key={model} value={model} />
          ))}
        </datalist>
      ) : null}
    </div>
  )
}
