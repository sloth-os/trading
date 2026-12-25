/** Registration mode, the demo model and the per-user limits. Changes apply at once, without a restart. */
import { useEffect, useRef, useState, type FormEvent } from 'react'

import { errorMessage, isApiError } from '@/lib/api'
import { formatDecimal } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, ErrorState, Field, Input, NumberInput, RadioGroup, SkeletonText, Switch, useConfirm, useToast } from '@/ui'

import { useRefusedFocus } from '../auth/focus'
import { useRuntimeSettings, useUpdateRuntimeSettings, type RegistrationMode, type RuntimeSettings } from './api'
import { changedSettings, followSaved, LIMIT_FIELDS, toFormValues, validateSettings, wholeNumber, type SettingsFormValues } from './settingsForm'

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
  const form = useRefusedFocus(errors)
  const saved = settings.data
  /** The settings behind the values that nobody has typed over. */
  const shown = useRef<RuntimeSettings | null>(null)

  useEffect(() => {
    // Another administrator, or another tab, may save something while somebody is typing here.
    if (!saved) return
    const before = shown.current
    shown.current = saved
    setValues((current) => (current && before ? followSaved(current, before, saved) : toFormValues(saved)))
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
  const changedBadge = (key: string, configured: string) => (overridden.has(key) ? <Badge>{`Changed from the installation default (${configured})`}</Badge> : undefined)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!dirty) return
    const found = validateSettings(values)
    setErrors(found)
    if (Object.keys(found).length > 0) return
    if (changes.registration_mode === 'open') {
      const allowance = wholeNumber(values.limits.llm_default_daily_token_limit) ? 'within the daily allowance' : 'without a limit'
      const ok = await confirm({ title: 'Open registration to everyone?', description: `Anyone who can reach this server will be able to create an account and use the shared model providers ${allowance}.`, confirmLabel: 'Open registration', tone: 'danger' })
      if (!ok) return
    }
    announce(save.mutateAsync(changes, { onError: (error) => isApiError(error) && setErrors(error.fieldErrors) }), {
      onSuccess: () => toast.success('Server settings saved'),
      onError: (error) => toast.error('Could not save the settings', error),
    })
  }

  const discard = () => {
    setValues(toFormValues(saved))
    setErrors({})
  }

  return (
    <form ref={form} onSubmit={(event) => void submit(event)} noValidate className="flex flex-col gap-4">
      <Card title="Registration" description="Who may create an account on this server." actions={changedBadge('registration_mode', MODES.find((mode) => mode.value === saved.configured.registration_mode)?.label ?? '')}>
        <RadioGroup aria-label="Registration mode" value={values.registration_mode} onValueChange={(registration_mode) => setValues({ ...values, registration_mode })} options={MODES} />
      </Card>

      <Card title="Demo model" description="A built-in scripted model that needs no key, so the AI pages can be tried before a real provider is connected." actions={changedBadge('demo_llm_enabled', saved.configured.demo_llm_enabled ? 'on' : 'off')}>
        <Switch checked={values.demo_llm_enabled} onCheckedChange={(demo_llm_enabled) => setValues({ ...values, demo_llm_enabled })} label="Offer the demo model to every user" description="Its output is canned and always labelled as demo. It sends nothing outside this server." />
      </Card>

      <Card title="Limits" description="Per-user ceilings that keep one person from exhausting the server. Lowering a limit never deletes anything: it only stops new items.">
        <div className="grid gap-4 md:grid-cols-2">
          <Field label="Starting cash of a new account" error={errors.default_starting_cash} hint="Simulated money, in the account's currency." labelAside={changedBadge('default_starting_cash', formatDecimal(saved.configured.default_starting_cash))}>
            <NumberInput value={values.default_starting_cash} maxDecimals={2} onValueChange={(default_starting_cash) => setValues({ ...values, default_starting_cash })} />
          </Field>
          {LIMIT_FIELDS.map((field) => (
            <Field key={field.key} label={field.label} hint={field.hint} error={errors[field.key]} labelAside={changedBadge(field.key, saved.configured[field.key].toLocaleString('en-US'))}>
              <Input inputMode="numeric" numeric value={values.limits[field.key]} onChange={(event) => setValues({ ...values, limits: { ...values.limits, [field.key]: event.target.value } })} />
            </Field>
          ))}
        </div>
      </Card>

      {save.error && !isApiError(save.error) ? <Callout tone="danger">{errorMessage(save.error, 'The settings were not saved.')}</Callout> : null}
      <div className="flex items-center justify-end gap-2">
        {/* Not `disabled`, which would drop the focus of whoever has just pressed them. */}
        <Button type="button" aria-disabled={!dirty || save.isPending || undefined} onClick={dirty && !save.isPending ? discard : undefined}>
          Discard changes
        </Button>
        <Button type="submit" variant="primary" aria-disabled={!dirty || undefined} loading={save.isPending}>
          Save settings
        </Button>
      </div>
    </form>
  )
}
