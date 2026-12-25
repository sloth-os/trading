import { useState, type FormEvent } from 'react'

import { useMeta } from '@/app/meta'
import { ApiError } from '@/lib/api/errors'
import { useSession } from '@/lib/session'
import { Button, Callout, Field, Input, useToast } from '@/ui'

import { AuthLayout } from './AuthLayout'
import { PASSWORD_MAY_BE_CHANGED, describeAuthError, newPasswordHint, type FormFailure } from './errors'
import { showMessage, useRefusedFocus } from './focus'
import { useCountdown } from './SignInPage'

export interface NewPasswordForm {
  current: string
  next: string
  confirm: string
}

/** The server's rules for the password that replaces a temporary one. */
export function validateNewPassword(form: NewPasswordForm, minLength: number): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!form.current) errors.current_password = 'Enter the temporary password you signed in with.'
  if (form.next.length < minLength) errors.new_password = `Use at least ${minLength} characters.`
  else if (form.next === form.current) errors.new_password = 'Choose a password that differs from the temporary one.'
  if (form.confirm !== form.next) errors.confirm = 'The two passwords are not the same.'
  return errors
}

/** After signing in with a temporary password: nothing else is open until the user has chosen their own. */
export function NewPasswordPage() {
  const { user, changePassword, signOut } = useSession()
  const meta = useMeta()
  const toast = useToast()
  const minLength = meta.data?.password_min_length ?? 10
  const [form, setForm] = useState<NewPasswordForm>({ current: '', next: '', confirm: '' })
  const [fields, setFields] = useState<Record<string, string>>({})
  const formElement = useRefusedFocus(fields)
  const [failure, setFailure] = useState<FormFailure | null>(null)
  const [busy, setBusy] = useState(false)
  const [blockedUntil, setBlockedUntil] = useState<number | null>(null)
  const wait = useCountdown(blockedUntil)
  const set = (key: keyof NewPasswordForm) => (event: { target: { value: string } }) => setForm((current) => ({ ...current, [key]: event.target.value }))

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || wait > 0) return
    const errors = validateNewPassword(form, minLength)
    setFields(errors)
    setFailure(null)
    if (Object.keys(errors).length > 0) return
    setBusy(true)
    try {
      // On success the route guard takes over and opens the start page.
      await changePassword(form.current, form.next)
      toast.success('Password changed', 'Use your new password from now on.')
    } catch (error) {
      if (error instanceof ApiError && error.code === 'invalid_credentials') {
        setFields({ current_password: 'That is not the temporary password.' })
      } else {
        const described = describeAuthError(error, PASSWORD_MAY_BE_CHANGED)
        setFailure(described)
        setFields(described.fields)
        setBlockedUntil(described.retryAfter ? Date.now() + described.retryAfter * 1000 : null)
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthLayout
      title="Choose a new password"
      description={`Your password was reset by the administrator of this server. Replace the temporary password to continue as ${user?.username ?? 'this user'}.`}
      aside={
        <Button variant="ghost" size="sm" onClick={() => void signOut().catch((error: unknown) => toast.error('Could not sign out', error))}>
          Sign out
        </Button>
      }
    >
      <form ref={formElement} onSubmit={submit} noValidate className="flex flex-col gap-3" aria-label="Choose a new password">
        <Field label="Temporary password" error={fields.current_password} required>
          <Input name="current_password" type="password" autoComplete="current-password" autoFocus value={form.current} onChange={set('current')} />
        </Field>
        <Field label="New password" error={fields.new_password} required hint={newPasswordHint(minLength)}>
          <Input name="new_password" type="password" autoComplete="new-password" value={form.next} onChange={set('next')} />
        </Field>
        <Field label="Repeat new password" error={fields.confirm} required>
          <Input name="confirm" type="password" autoComplete="new-password" value={form.confirm} onChange={set('confirm')} />
        </Field>
        {failure ? (
          <div ref={showMessage}>
            <Callout tone={failure.tone} title={failure.title}>
              {failure.message}
            </Callout>
          </div>
        ) : null}
        <Button type="submit" variant="primary" size="lg" loading={busy} disabled={wait > 0} className="mt-1">
          {wait > 0 ? `Try again in ${wait}s` : 'Save new password'}
        </Button>
      </form>
    </AuthLayout>
  )
}
