import { useState, type FormEvent } from 'react'

import { ApiError } from '@/lib/api/errors'
import { useUser, useSession } from '@/lib/session'
import { Button, Callout, Card, Field, Input, KeyValueList, Time, useToast } from '@/ui'

import { showMessage, useRefusedFocus } from '../auth/focus'
import { PasswordAgainField, passwordProblem } from '../auth/PasswordAgain'

/** The fields of the form that show a message of their own. */
const FIELDS = ['display_name', 'email']

export function ProfileSection() {
  const user = useUser()
  const { updateProfile } = useSession()
  const toast = useToast()
  const [displayName, setDisplayName] = useState(user.display_name)
  const [email, setEmail] = useState(user.email ?? '')
  const [password, setPassword] = useState('')
  const [fields, setFields] = useState<Record<string, string>>({})
  const form = useRefusedFocus(fields)
  const [failure, setFailure] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const emailChanged = email.trim() !== (user.email ?? '')
  const dirty = displayName.trim() !== user.display_name || emailChanged

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!dirty) return
    setFailure(null)
    if (emailChanged && !password) {
      setFields({ current_password: 'Enter your password to change the e-mail address.' })
      return
    }
    setFields({})
    setBusy(true)
    try {
      await updateProfile({ display_name: displayName.trim(), ...(emailChanged ? { email: email.trim() || null, current_password: password } : {}) })
      setPassword('')
      toast.success('Profile saved')
    } catch (error) {
      const refused = passwordProblem(error)
      if (refused) setFields({ current_password: refused })
      else if (error instanceof ApiError && error.isValidation && FIELDS.some((field) => field in error.fieldErrors)) setFields(error.fieldErrors)
      else if (error instanceof ApiError && error.code === 'already_exists') setFields({ email: error.message })
      else setFailure(error instanceof Error ? error.message : 'Could not save the profile.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid gap-4 page-lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <Card title="Profile" description="How you appear to yourself and, on leaderboards you join, to other users of this server.">
        <form ref={form} onSubmit={submit} noValidate className="flex max-w-md flex-col gap-3" aria-label="Profile">
          <Field label="Display name" error={fields.display_name} hint="Shown instead of your user name. Up to 64 characters.">
            <Input name="display_name" autoComplete="name" maxLength={64} value={displayName} onChange={(event) => setDisplayName(event.target.value)} />
          </Field>
          <Field label="E-mail" error={fields.email} labelAside="Optional" hint="Only stored for your own reference; this server sends no e-mail.">
            <Input name="email" type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} />
          </Field>
          {emailChanged ? <PasswordAgainField reason="A new address needs your password, so that nobody changes it at an unlocked screen." value={password} onChange={setPassword} error={fields.current_password} /> : null}
          {failure ? (
            <div ref={showMessage}>
              <Callout tone="danger">{failure}</Callout>
            </div>
          ) : null}
          <div>
            {/* Not `disabled`, which would drop the focus of whoever has just saved. */}
            <Button type="submit" variant="primary" loading={busy} aria-disabled={!dirty || undefined}>
              Save profile
            </Button>
          </div>
        </form>
      </Card>
      <Card title="Account">
        <KeyValueList
          items={[
            { label: 'User name', value: <span className="wrap-anywhere">{user.username}</span> },
            { label: 'Role', value: user.role === 'admin' ? 'Administrator' : 'User' },
            { label: 'Member since', value: user.created_at ? <Time value={user.created_at} format="date" /> : '\u2014' },
            { label: 'Last sign-in', value: user.last_login_at ? <Time value={user.last_login_at} /> : '\u2014' },
          ]}
        />
      </Card>
    </div>
  )
}
