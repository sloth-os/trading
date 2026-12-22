/** Registration mode, the demo model and the per-user limits. Changes apply at once, without a restart. */
import { useEffect, useState, type FormEvent } from 'react'

import { errorMessage, isApiError } from '@/lib/api'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, ErrorState, Field, Input, NumberInput, RadioGroup, SkeletonText, Switch, useConfirm, useToast } from '@/ui'

import { useRuntimeSettings, useUpdateRuntimeSettings, type RegistrationMode } from './api'
import { changedSettings, LIMIT_FIELDS, toFormValues, validateSettings, type SettingsFormValues } from './settingsForm'

const MODES: readonly { value: RegistrationMode; label: string; description: string }[] = [
  { value: 'open', label: 'Open', description: 'Anyone who can reach this server can create an account.' },
  { value: 'invite', label: 'By invitation', description: 'A new account needs an invitation code that you create under Invites.' },
  { value: 'closed', label: 'Closed', description: 'Nobody can register. Existing users keep signing in.' },
]

export function SettingsPanel() {
  const settings = useRuntimeSettings()
  const save = useUpdateRuntimeSettings()
  const toast = useToast()
  const confirm = useConfirm()
  const [values, setValues] = useState<SettingsFormValues | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const saved = settings.data

  useEffect(() => {
    // Fill the form once the settings arrive, and again after a save returns the normalised values.
    if (saved) setValues(toFormValues(saved))
  }, [saved])

  if (settings.error && !saved) return <ErrorState error={settings.error} title="Could not load the server settings" onRetry={() => void settings.refetch()} />
  if (!saved || !values) {
    return (
      <Card title="Registration">
        <SkeletonText lines={6} />
      </Card>
    )
  }

  const changes = changedSettings(values, saved)
  const dirty = Object.keys(changes).length > 0
  const overridden = new Set(saved.overridden)
  const changedBadge = (key: string) => (overridden.has(key) ? <Badge>Changed from the installation default</Badge> : undefined)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const found = validateSettings(values)
    setErrors(found)
    if (Object.keys(found).length > 0) return
    if (changes.registration_mode === 'open') {
      const ok = await confirm({ title: 'Open registration to everyone?', description: 'Anyone who can reach this server will be able to create an account and use the shared model providers within the daily allowance.', confirmLabel: 'Open registration', tone: 'danger' })
      if (!ok) return
    }
    announce(save.mutateAsync(changes, { onError: (error) => isApiError(error) && setErrors(error.fieldErrors) }), {
      onSuccess: () => toast.success('Server settings saved'),
      onError: (error) => toast.error('Could not save the settings', error),
    })
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="flex flex-col gap-4">
      <Card title="Registration" description="Who may create an account on this server." actions={changedBadge('registration_mode')}>
        <RadioGroup aria-label="Registration mode" value={values.registration_mode} onValueChange={(registration_mode) => setValues({ ...values, registration_mode })} options={MODES} />
      </Card>

      <Card title="Demo model" description="A built-in scripted model that needs no key, so the AI pages can be tried before a real provider is connected." actions={changedBadge('demo_llm_enabled')}>
        <Switch checked={values.demo_llm_enabled} onCheckedChange={(demo_llm_enabled) => setValues({ ...values, demo_llm_enabled })} label="Offer the demo model to every user" description="Its output is canned and always labelled as demo. It sends nothing outside this server." />
      </Card>

      <Card title="Limits" description="Per-user ceilings that keep one person from exhausting the server. Lowering a limit never deletes anything: it only stops new items.">
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Starting cash of a new account" error={errors.default_starting_cash} hint="Simulated money, in the account's currency." labelAside={changedBadge('default_starting_cash')}>
            <NumberInput value={values.default_starting_cash} maxDecimals={2} onValueChange={(default_starting_cash) => setValues({ ...values, default_starting_cash })} />
          </Field>
          {LIMIT_FIELDS.map((field) => (
            <Field key={field.key} label={field.label} hint={field.hint} error={errors[field.key]} labelAside={changedBadge(field.key)}>
              <Input inputMode="numeric" numeric value={values.limits[field.key]} onChange={(event) => setValues({ ...values, limits: { ...values.limits, [field.key]: event.target.value } })} />
            </Field>
          ))}
        </div>
      </Card>

      {save.error && !isApiError(save.error) ? <Callout tone="danger">{errorMessage(save.error, 'The settings were not saved.')}</Callout> : null}
      <div className="flex items-center justify-end gap-2">
        <Button type="button" disabled={!dirty || save.isPending} onClick={() => { setValues(toFormValues(saved)); setErrors({}) }}>
          Discard changes
        </Button>
        <Button type="submit" variant="primary" disabled={!dirty} loading={save.isPending}>
          Save settings
        </Button>
      </div>
    </form>
  )
}
