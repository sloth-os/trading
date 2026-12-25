import { useState, type FormEvent } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router'

import { useMeta } from '@/app/meta'
import { isApiError, NO_ANSWER } from '@/lib/api/errors'
import { useSession } from '@/lib/session'
import { Button, Callout, ErrorState, Field, Input, SkeletonText } from '@/ui'

import { AuthLayout } from './AuthLayout'
import { describeAuthError, newPasswordHint, type FormFailure } from './errors'
import { showMessage, useRefusedFocus } from './focus'
import { useCountdown } from './SignInPage'

/** Refusals that depend on the registration mode of the server, not on what was entered. */
const MODE_CHANGED = new Set(['invite_required', 'registration_closed'])
const USERNAME_RULE = /^[a-z0-9][a-z0-9_.-]{1,30}[a-z0-9]$/

export interface RegistrationForm {
  username: string
  displayName: string
  email: string
  password: string
  confirm: string
  inviteCode: string
}

/** Client-side checks that mirror the server's rules, so most mistakes are caught before a round trip. */
export function validateRegistration(form: RegistrationForm, options: { passwordMinLength: number; inviteRequired: boolean }): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!USERNAME_RULE.test(form.username.trim().toLowerCase())) {
    errors.username = 'Use 3 to 32 letters, digits, dots, dashes or underscores, starting and ending with a letter or digit.'
  }
  if (form.email.trim() && !/^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$/.test(form.email.trim())) errors.email = 'Enter a valid e-mail address, or leave it empty.'
  if (form.password.length < options.passwordMinLength) errors.password = `Use at least ${options.passwordMinLength} characters.`
  if (form.confirm !== form.password) errors.confirm = 'The two passwords are not the same.'
  if (options.inviteRequired && !form.inviteCode.trim()) errors.invite_code = 'Enter the invitation code you were given.'
  return errors
}

export function RegisterPage() {
  const { register } = useSession()
  const meta = useMeta()
  const location = useLocation()
  const [params] = useSearchParams()
  const [form, setForm] = useState<RegistrationForm>({ username: '', displayName: '', email: '', password: '', confirm: '', inviteCode: params.get('invite') ?? '' })
  const [fields, setFields] = useState<Record<string, string>>({})
  const formElement = useRefusedFocus(fields)
  const [failure, setFailure] = useState<FormFailure | null>(null)
  const [busy, setBusy] = useState(false)
  const [blockedUntil, setBlockedUntil] = useState<number | null>(null)
  const wait = useCountdown(blockedUntil)
  const set = (key: keyof RegistrationForm) => (event: { target: { value: string } }) => setForm((current) => ({ ...current, [key]: event.target.value }))

  const signInLink = (
    <>
      Already have an account?{' '}
      <Link to={{ pathname: '/sign-in', search: location.search }} state={location.state} className="rounded-xs text-accent-text underline-offset-2 hover:underline">
        Sign in
      </Link>
    </>
  )

  if (meta.isPending) {
    return (
      <AuthLayout title="Create an account">
        <SkeletonText lines={5} />
      </AuthLayout>
    )
  }
  if (meta.isError) {
    return (
      <AuthLayout title="Create an account" aside={signInLink}>
        <ErrorState error={meta.error} title="Could not load the registration rules" onRetry={() => void meta.refetch()} compact />
      </AuthLayout>
    )
  }
  if (meta.data.registration_mode === 'closed') {
    return (
      <AuthLayout title="Create an account" aside={signInLink}>
        <Callout tone="info" title="Registration is closed">
          This server does not accept new accounts. Its administrator can change that.
        </Callout>
      </AuthLayout>
    )
  }

  const inviteRequired = meta.data.registration_mode === 'invite'
  const passwordMinLength = meta.data.password_min_length

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || wait > 0) return
    const errors = validateRegistration(form, { passwordMinLength, inviteRequired })
    setFields(errors)
    setFailure(null)
    if (Object.keys(errors).length > 0) return
    setBusy(true)
    try {
      await register({
        username: form.username.trim().toLowerCase(),
        password: form.password,
        display_name: form.displayName.trim(),
        email: form.email.trim() || null,
        invite_code: form.inviteCode.trim() || null,
      })
    } catch (error) {
      const described = describeAuthError(error, `${NO_ANSWER.title}. Your account may have been created: try to sign in with it before you register again.`)
      setFailure(described)
      setFields(described.fields)
      // The mode was changed while this page was open: it now asks for the code, or says that nobody can register.
      if (isApiError(error) && MODE_CHANGED.has(error.code)) void meta.refetch()
      setBlockedUntil(described.retryAfter ? Date.now() + described.retryAfter * 1000 : null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthLayout title="Create an account" description="Accounts trade simulated money only. No real orders are ever sent." aside={signInLink}>
      <form ref={formElement} onSubmit={submit} noValidate className="flex flex-col gap-3" aria-label="Create an account">
        {inviteRequired ? (
          <Field label="Invitation code" error={fields.invite_code} required hint="This server is invitation-only.">
            <Input name="invite_code" autoComplete="off" spellCheck={false} value={form.inviteCode} onChange={set('inviteCode')} />
          </Field>
        ) : null}
        <Field label="User name" error={fields.username} required hint="Lower-case letters, digits, dots, dashes and underscores.">
          <Input name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} maxLength={32} value={form.username} onChange={set('username')} />
        </Field>
        <Field label="Display name" error={fields.display_name} labelAside="Optional">
          <Input name="display_name" autoComplete="name" maxLength={64} value={form.displayName} onChange={set('displayName')} />
        </Field>
        <Field label="E-mail" error={fields.email} labelAside="Optional">
          <Input name="email" type="email" autoComplete="email" value={form.email} onChange={set('email')} />
        </Field>
        <Field label="Password" error={fields.password} required hint={newPasswordHint(passwordMinLength)}>
          <Input name="password" type="password" autoComplete="new-password" value={form.password} onChange={set('password')} />
        </Field>
        <Field label="Repeat password" error={fields.confirm} required>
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
          {wait > 0 ? `Try again in ${wait}s` : 'Create account'}
        </Button>
      </form>
    </AuthLayout>
  )
}
