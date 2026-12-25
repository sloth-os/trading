import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useLocation } from 'react-router'

import { useMeta } from '@/app/meta'
import { isApiError } from '@/lib/api'
import { useSession } from '@/lib/session'
import { Button, Callout, Field, Input, useToast } from '@/ui'

import { AuthLayout } from './AuthLayout'
import { describeAuthError, type FormFailure } from './errors'

/** Seconds left until `until` (epoch ms), ticking once a second; 0 when there is nothing to wait for. */
export function useCountdown(until: number | null): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (until === null) return
    setNow(Date.now())
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [until])
  return until === null ? 0 : Math.max(0, Math.ceil((until - now) / 1000))
}

export function SignInPage() {
  const { signIn } = useSession()
  const { toast } = useToast()
  const meta = useMeta()
  const location = useLocation()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [fields, setFields] = useState<Record<string, string>>({})
  const [failure, setFailure] = useState<FormFailure | null>(null)
  const [busy, setBusy] = useState(false)
  const [blockedUntil, setBlockedUntil] = useState<number | null>(null)
  const wait = useCountdown(blockedUntil)
  const usernameInput = useRef<HTMLInputElement>(null)
  const passwordInput = useRef<HTMLInputElement>(null)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || wait > 0) return
    const missing: Record<string, string> = {}
    if (!username.trim()) missing.username = 'Enter your user name.'
    if (!password) missing.password = 'Enter your password.'
    setFields(missing)
    setFailure(null)
    if (missing.username) return usernameInput.current?.focus()
    if (missing.password) return passwordInput.current?.focus()
    setBusy(true)
    try {
      // On success the route guard takes over and opens the page that was asked for.
      const { failedSignIns } = await signIn({ username: username.trim(), password })
      if (failedSignIns > 0) {
        toast({
          title: failedSignIns === 1 ? 'One sign-in failed since your last visit' : `${failedSignIns} sign-ins failed since your last visit`,
          description: 'If that was not you, somebody is trying passwords on your account: use a long one that you use nowhere else.',
          tone: 'warning',
          duration: 30_000,
        })
      }
    } catch (error) {
      const described = describeAuthError(error)
      setFailure(described)
      setFields(described.fields)
      setBlockedUntil(described.retryAfter ? Date.now() + described.retryAfter * 1000 : null)
      // Refused, or this account is paused for so long that somebody else may sign in meanwhile. Without a connection
      // and in the few seconds after too many attempts nobody has looked at the password: it stays.
      if (isApiError(error) && (error.status === 401 || error.status === 403)) setPassword('')
      passwordInput.current?.focus()
    } finally {
      setBusy(false)
    }
  }

  const canRegister = meta.data ? meta.data.registration_mode !== 'closed' : false
  return (
    <AuthLayout
      title="Sign in"
      aside={
        <div className="flex flex-col gap-2">
          {canRegister ? (
            <p>
              New here?{' '}
              <Link to={{ pathname: '/register', search: location.search }} state={location.state} className="rounded-xs text-accent-text underline-offset-2 hover:underline">
                Create an account
              </Link>
            </p>
          ) : meta.data ? (
            <p>Registration is closed on this server. Its administrator can change that.</p>
          ) : null}
          <p>Forgot your password? Ask the administrator of this server for a temporary one.</p>
        </div>
      }
    >
      <form onSubmit={submit} noValidate className="flex flex-col gap-3" aria-label="Sign in">
        {failure ? (
          <Callout tone={failure.tone} title={failure.title}>
            {failure.message}
          </Callout>
        ) : null}
        <Field label="User name" error={fields.username} required>
          <Input ref={usernameInput} name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} autoFocus value={username} onChange={(event) => setUsername(event.target.value)} />
        </Field>
        <Field label="Password" error={fields.password} required>
          <Input ref={passwordInput} name="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} />
        </Field>
        <Button type="submit" variant="primary" size="lg" loading={busy} disabled={wait > 0} className="mt-1">
          {wait > 0 ? `Try again in ${wait}s` : 'Sign in'}
        </Button>
      </form>
    </AuthLayout>
  )
}
