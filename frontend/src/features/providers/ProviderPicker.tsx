/** Provider and model choice for a thread, an analysis or an agent. "Default" follows the rule of `answering.ts`. */
import { Link } from 'react-router'

import { Badge, Button, Field, Input, Select } from '@/ui'

import { answeringProvider, resolveDefaultProvider, type Answer, type ProviderChoice } from './answering'
import { useProviders, type Provider } from './api'

export { resolveDefaultProvider, type ProviderChoice }

export const DEMO_LABEL = 'Demo model (not an LLM)'

/** How the provider that would answer is named in the interface. */
export function providerLabel(provider: Pick<Provider, 'name' | 'demo' | 'system'>): string {
  if (provider.demo) return DEMO_LABEL
  return provider.system ? `${provider.name} (shared)` : provider.name
}

/** Who answers where no provider is chosen, inside a sentence; null when nobody does. */
export function defaultInWords(providers: readonly Provider[]): string | null {
  const provider = resolveDefaultProvider(providers)
  return provider && (provider.demo ? 'the demo model' : providerLabel(provider))
}

/** Who answers, as a value of its own, with the model that was chosen. */
export function answerInWords({ provider, missed, chosen }: Answer<Provider>, model = ''): string {
  if (!provider) return 'No model provider answers'
  return `${providerLabel(provider)}${chosen && !missed && model ? `, ${model}` : ''}`
}

/** What to say when the chosen provider does not answer; null when it does, or when none is chosen. */
export function missedChoice({ missed, chosen, provider }: Answer<Provider>): string | null {
  if (!missed) return null
  const reason = chosen ? `“${chosen.name}” is disabled` : 'The model provider chosen here is not available'
  const instead = provider && defaultInWords([provider])
  return instead ? `${reason}: ${instead} answers instead.` : `${reason}, and no other one answers by default.`
}

export function ProviderPicker({ value, onChange, disabled, compact }: { value: ProviderChoice; onChange: (choice: ProviderChoice) => void; disabled?: boolean; compact?: boolean }) {
  const providers = useProviders()
  const all = providers.data ?? []
  const list = all.filter((provider) => provider.enabled || provider.id === value.providerId)
  const answer = answeringProvider(all, value)
  const missed = providers.data ? missedChoice(answer) : null
  const fallback = resolveDefaultProvider(all)
  /** Whose models can be named: only those of a chosen provider that answers. */
  const chosen = value.providerId !== null && !answer.missed ? answer.provider : null
  const options = [
    { value: '', label: providers.data ? `Default: ${fallback ? providerLabel(fallback) : 'none'}` : 'Default provider' },
    ...list.map((provider) => ({ value: String(provider.id), label: `${providerLabel(provider)}${provider.enabled ? '' : ' (disabled)'}` })),
    // A stored choice that the list does not hold: still loading, or no provider of this user any more.
    ...(value.providerId !== null && !list.some((provider) => provider.id === value.providerId) ? [{ value: String(value.providerId), label: providers.data ? 'Not available' : 'Loading…' }] : []),
  ]
  const models = chosen?.models ?? []
  const listId = `provider-models-${value.providerId ?? 'default'}`
  return (
    <div className={compact ? 'flex flex-col gap-3' : 'grid gap-4 sm:grid-cols-2'}>
      <Field
        label="Model provider"
        hint={
          providers.isError && !providers.data ? (
            <span className="inline-flex flex-wrap items-center gap-1.5">
              The model providers could not be loaded.
              <Button variant="link" size="sm" loading={providers.isFetching} onClick={() => void providers.refetch()}>
                Try again
              </Button>
            </span>
          ) : !providers.data ? undefined : (
            <>
              {missed ? <span className="text-warning">{missed} </span> : null}
              {answer.provider?.demo ? (
                <span className="inline-flex flex-wrap items-center gap-1.5">
                  <Badge tone="warning">Demo</Badge> Scripted answers, not a model.{' '}
                  <Link to="/settings/providers" className="text-accent-text hover:underline">
                    Connect your own model
                  </Link>
                </span>
              ) : answer.provider ? (
                'Prompts and the data they contain are sent to this endpoint.'
              ) : (
                <>
                  Nobody answers by default. Choose a provider here, or make one the default under{' '}
                  <Link to="/settings/providers" className="text-accent-text hover:underline">
                    Settings → Model providers
                  </Link>
                  .
                </>
              )}
            </>
          )
        }
      >
        <Select value={value.providerId === null ? '' : String(value.providerId)} onValueChange={(next) => onChange({ providerId: next === '' ? null : Number(next), model: '' })} options={options} disabled={disabled || providers.isPending} />
      </Field>
      <Field label="Model" hint={chosen ? (chosen.demo ? 'The demo has a single scripted model.' : `Leave empty to use the provider’s default${chosen.default_model ? ` (${chosen.default_model})` : ''}.`) : 'The default provider answers with its own default model. Choose a provider to name another model.'}>
        <Input value={chosen ? value.model : ''} onChange={(event) => onChange({ ...value, model: event.target.value })} placeholder={(chosen ?? answer.provider)?.default_model || 'Provider default'} list={models.length > 0 ? listId : undefined} disabled={disabled || !chosen || chosen.demo} autoComplete="off" spellCheck={false} />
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
