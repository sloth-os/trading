/**
 * Add or edit a model provider. The API key field is write-only: it starts empty, the stored key is never
 * sent to the browser (only a hint of its last characters), and leaving the field empty keeps the stored key.
 */
import { useLayoutEffect, useRef, useState, type FormEvent } from 'react'

import { ApiError } from '@/lib/api/errors'
import { errorMessage } from '@/lib/api'
import { counted } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Checkbox, Dialog, Field, Input, Select, Switch, useToast, revealInDialog } from '@/ui'

import { useRefusedFocus } from '../auth/focus'
import { useProviderMutations, type ConnectionResult, type Preset, type Protocol, type Provider, type ProviderScope } from './api'
import { ConnectionReport } from './ConnectionReport'
import {
  applyPreset,
  CUSTOM_PRESET,
  effectiveRequestUrl,
  emptyProviderForm,
  formFromProvider,
  isOfficialAnthropic,
  leavesHost,
  presetKey,
  presetLabel,
  PROTOCOL_LABELS,
  toCreateBody,
  toPatchBody,
  toProbeBody,
  validateProviderForm,
  type ProviderFormErrors,
  type ProviderFormState,
} from './form'

export interface ProviderFormProps {
  scope?: ProviderScope
  presets: readonly Preset[]
  /** The provider to edit; null to add one. */
  provider: Provider | null
  onSaved: (provider: Provider) => void
  onCancel: () => void
}

const SERVER_FIELDS: Record<string, keyof ProviderFormErrors> = { name: 'name', base_url: 'baseUrl', default_model: 'model', training_until: 'trainingUntil', 'params.max_output_tokens': 'maxOutputTokens', 'params.temperature': 'temperature' }

export function ProviderForm({ scope = 'user', presets, provider, onSaved, onCancel }: ProviderFormProps) {
  const system = scope === 'system'
  const { create, update, probe } = useProviderMutations(scope)
  const [state, setState] = useState<ProviderFormState>(() => (provider ? formFromProvider(provider, presets) : emptyProviderForm()))
  const [errors, setErrors] = useState<ProviderFormErrors>({})
  const form = useRefusedFocus(errors)
  const requestDefaults = useRef<HTMLDetailsElement>(null)
  useLayoutEffect(() => {
    if (requestDefaults.current && (errors.maxOutputTokens || errors.temperature)) requestDefaults.current.open = true
  }, [errors])
  const [failure, setFailure] = useState<string | null>(null)
  const toast = useToast()
  const whenGone = useWhenGone()
  // System providers are tested with a typed key here, or after saving with their stored key.
  const probed = toProbeBody(state, provider && !system && !state.clearKey ? provider.id : null)
  const [settings, endpoint] = [JSON.stringify(probed), JSON.stringify([probed.protocol, probed.base_url])]
  // What an endpoint answered is shown beside the settings it was asked with, and beside no others.
  const [report, setReport] = useState<{ settings: string; result: ConnectionResult } | null>(null)
  const result = report?.settings === settings ? report.result : null
  const [listed, setListed] = useState<{ endpoint: string; models: string[]; note: string | null }>({ endpoint, models: provider?.models ?? [], note: null })
  const { models, note: discoverNote } = listed.endpoint === endpoint ? listed : { models: [], note: null }
  const [discovering, setDiscovering] = useState(false)

  const set = (changes: Partial<ProviderFormState>) => setState((current) => ({ ...current, ...changes }))
  const requestUrl = effectiveRequestUrl(state.protocol, state.baseUrl, presets)
  const official = isOfficialAnthropic(state.protocol, state.baseUrl)
  const selectedPreset = presets.find((preset) => presetKey(preset) === state.preset)
  const keyStays = provider?.has_key === true && !leavesHost(provider.base_url, state.baseUrl)
  const keyPlaceholder = keyStays ? `Stored key ${provider.api_key_hint || '…'}: leave empty to keep it` : selectedPreset?.key_hint ? `For example ${selectedPreset.key_hint}` : 'Paste the key'
  const saving = create.isPending || update.isPending

  const check = (): boolean => {
    const found = validateProviderForm(state)
    setErrors(found)
    return Object.keys(found).length === 0
  }

  const runProbe = (discover: boolean) => {
    setFailure(null)
    const found = validateProviderForm(state)
    if (found.baseUrl) {
      setErrors({ baseUrl: found.baseUrl })
      return
    }
    setDiscovering(discover)
    setListed({ endpoint, models, note: null })
    probe.mutate(probed, {
      onSuccess: (outcome) => {
        const none = outcome.models.length === 0
        const note = none ? 'The endpoint did not list its models: type the model id.' : `${counted(outcome.models.length, 'model')} found: choose from the suggestions of the model field.`
        setListed({ endpoint, models: none ? models : outcome.models, note: discover ? note : null })
        if (!discover || (none && !outcome.ok)) setReport({ settings, result: outcome })
      },
      onError: (error) => {
        if (error instanceof ApiError && error.fieldErrors.base_url) setErrors({ baseUrl: error.fieldErrors.base_url })
        else setFailure(errorMessage(error, 'The connection test could not run.'))
      },
      onSettled: () => setDiscovering(false),
    })
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setFailure(null)
    if (!check()) return
    const unsure = provider ? undefined : 'The provider may have been saved. Look at the list of providers before you add it again.'
    const onError = (error: unknown) => {
      if (error instanceof ApiError && error.isValidation) {
        const mapped: ProviderFormErrors = {}
        for (const [field, message] of Object.entries(error.fieldErrors)) {
          const key = SERVER_FIELDS[field.replace(/^body\./, '')]
          if (key) mapped[key] = message
        }
        if (Object.keys(mapped).length > 0) {
          setErrors(mapped)
          return
        }
      }
      setFailure(errorMessage(error, 'The provider could not be saved.', unsure))
    }
    const answer = provider ? update.mutateAsync({ id: provider.id, changes: toPatchBody(state, provider, system) }, { onSuccess: onSaved, onError }) : create.mutateAsync(toCreateBody(state, system), { onSuccess: onSaved, onError })
    announce(answer, { onSuccess: (saved) => toast.success(`${saved.name} saved`), onError: whenGone((error) => toast.error('Could not save the provider', error, unsure)) })
  }

  const presetOptions = [...presets.map((preset) => ({ value: presetKey(preset), label: presetLabel(preset, presets) })), { value: CUSTOM_PRESET, label: 'Custom endpoint' }]

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onCancel()
      }}
      size="lg"
      modalOnly
      title={provider ? `Edit ${provider.name}` : system ? 'Add a shared provider' : 'Add a model provider'}
      description={system ? 'A shared provider can be used, never read, by every user and is metered against their daily token allowance.' : 'Connect any OpenAI-compatible or Anthropic-compatible endpoint with your own key.'}
      footer={
        <>
          <Button onClick={onCancel}>Cancel</Button>
          <Button onClick={() => runProbe(false)} loading={probe.isPending && !discovering} disabled={probe.isPending}>
            Test connection
          </Button>
          <Button type="submit" form="provider-form" variant="primary" loading={saving}>
            {provider ? 'Save changes' : 'Save provider'}
          </Button>
        </>
      }
    >
      <form ref={form} id="provider-form" onSubmit={submit} noValidate className="flex flex-col gap-4">
        <Callout tone="info" title="Prompts are sent to this endpoint">
          Everything a feature puts into a prompt (your instructions, account and position data, market data, strategy specs) is sent to the endpoint you configure here, under that provider’s terms. The key is stored encrypted on this server and is never shown again.
        </Callout>
        {failure ? (
          <div ref={revealInDialog}>
            <Callout tone="danger">{failure}</Callout>
          </div>
        ) : null}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Preset" hint="Fills the protocol and base URL of a well-known provider.">
            <Select value={state.preset} onValueChange={(key) => set(applyPreset(state, key, presets))} options={presetOptions} />
          </Field>
          <Field label="Name" error={errors.name} required>
            <Input name="name" value={state.name} maxLength={64} autoComplete="off" onChange={(event) => set({ name: event.target.value })} />
          </Field>
        </div>
        <Field label="Protocol" hint={provider ? 'The protocol of a saved provider cannot change: add another provider instead.' : undefined}>
          <Select<Protocol> value={state.protocol} disabled={provider !== null} onValueChange={(protocol) => set({ protocol, preset: CUSTOM_PRESET })} options={[{ value: 'openai', label: PROTOCOL_LABELS.openai }, { value: 'anthropic', label: PROTOCOL_LABELS.anthropic }]} />
        </Field>
        <Field
          label="Base URL"
          error={errors.baseUrl}
          required
          hint={
            requestUrl ? (
              <span className="break-all">
                Requests go to <code className="font-mono text-xs text-fg">{requestUrl}</code>
              </span>
            ) : (
              'The address of the API, for example https://api.example.com/v1. A pasted /chat/completions or /v1/messages is removed.'
            )
          }
        >
          <Input name="base_url" type="url" inputMode="url" value={state.baseUrl} autoComplete="off" spellCheck={false} placeholder="https://" onChange={(event) => set({ baseUrl: event.target.value, preset: CUSTOM_PRESET })} />
        </Field>
        <Field
          label="API key"
          hint={
            keyStays
              ? `A key is stored (${provider.api_key_hint || 'hidden'}). It cannot be read back; type a new key to replace it.`
              : provider?.has_key
                ? 'The stored key belongs to the previous host and is deleted when you save: enter the key for this one.'
                : 'Stored encrypted on the server and never shown again. Local endpoints may not need one.'
          }
        >
          <Input name="api_key" type="password" value={state.apiKey} autoComplete="off" spellCheck={false} placeholder={keyPlaceholder} disabled={keyStays && state.clearKey} onChange={(event) => set({ apiKey: event.target.value })} />
        </Field>
        {keyStays ? <Checkbox label="Remove the stored key" checked={state.clearKey} onCheckedChange={(clearKey) => set({ clearKey, apiKey: clearKey ? '' : state.apiKey })} /> : null}
        <Field
          label="Model"
          error={errors.model}
          hint={discoverNote ?? 'The model id features use unless they name another one.'}
          labelAside={
            <Button variant="link" size="sm" onClick={() => runProbe(true)} loading={discovering} disabled={probe.isPending}>
              Discover models
            </Button>
          }
        >
          <Input name="default_model" value={state.model} autoComplete="off" spellCheck={false} list="provider-form-models" maxLength={128} onChange={(event) => set({ model: event.target.value, /* The stored date belongs to the stored model. */ trainingUntil: provider?.training_until === state.trainingUntil ? '' : state.trainingUntil })} />
        </Field>
        <datalist id="provider-form-models">
          {models.map((model) => (
            <option key={model} value={model} />
          ))}
        </datalist>
        <Field label="Training data until" error={errors.trainingUntil} hint="Optional. The month the training data of this model ends, as its maker states it, for example 2025-06. No endpoint reports it. Agents in replay worlds and trials then say whether the model can know the period.">
          <Input name="training_until" value={state.trainingUntil} autoComplete="off" spellCheck={false} placeholder="YYYY-MM" maxLength={7} className="sm:max-w-48" onChange={(event) => set({ trainingUntil: event.target.value })} />
        </Field>
        {result ? (
          <div ref={revealInDialog}>
            <ConnectionReport
              result={result}
              onUseUrl={(url) => {
                set({ baseUrl: url, preset: CUSTOM_PRESET })
                // The button goes away with the report.
                form.current?.querySelector<HTMLElement>('[name="base_url"]')?.focus()
              }}
            />
          </div>
        ) : null}
        <div className="flex flex-col gap-3">
          <Switch label={system ? 'Default shared provider' : 'Use as my default provider'} description="Features use the default unless a conversation, an analysis or an agent names another provider." checked={state.isDefault} onCheckedChange={(isDefault) => set({ isDefault })} />
          <Switch label="Enabled" description="A disabled provider keeps its settings but is not used." checked={state.enabled} onCheckedChange={(enabled) => set({ enabled })} />
          {system ? <Switch label="Shared with every user" description="Users can use it without seeing its key; usage counts against their daily token allowance." checked={state.shared} onCheckedChange={(shared) => set({ shared })} /> : null}
          {official ? (
            <Switch
              label="Server-side refusal fallbacks"
              description="When the model declines a request, Anthropic’s API may answer with a fallback model instead. The interface then names the model that actually served the turn. Only the official endpoint supports this."
              checked={state.serverFallbacks}
              onCheckedChange={(serverFallbacks) => set({ serverFallbacks })}
            />
          ) : null}
        </div>
        <details ref={requestDefaults} className="rounded-md border border-line px-3 py-2">
          <summary className="cursor-pointer text-sm font-medium">Request defaults (optional)</summary>
          <div className="mt-3 grid gap-4 sm:grid-cols-3">
            <Field label="Output limit (tokens)" error={errors.maxOutputTokens}>
              <Input inputMode="numeric" value={state.maxOutputTokens} onChange={(event) => set({ maxOutputTokens: event.target.value })} />
            </Field>
            <Field label="Effort" hint="Sent only where supported.">
              <Select value={state.effort} onValueChange={(effort) => set({ effort })} options={[{ value: 'low', label: 'Low' }, { value: 'medium', label: 'Medium' }, { value: 'high', label: 'High' }]} placeholder="Endpoint default" />
            </Field>
            <Field label="Temperature" error={errors.temperature} hint="Ignored by models that reject it.">
              <Input inputMode="decimal" value={state.temperature} onChange={(event) => set({ temperature: event.target.value })} />
            </Field>
          </div>
        </details>
      </form>
    </Dialog>
  )
}
