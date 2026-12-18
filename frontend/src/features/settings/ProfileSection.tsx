import { useState, type FormEvent } from 'react'

import { ApiError } from '@/lib/api/errors'
import { useUser, useSession } from '@/lib/session'
import { Button, Callout, Card, Field, Input, KeyValueList, Time, useToast } from '@/ui'

export function ProfileSection() {
  const user = useUser()
  const { updateProfile } = useSession()
  const toast = useToast()
  const [displayName, setDisplayName] = useState(user.display_name)
  const [email, setEmail] = useState(user.email ?? '')
  const [fields, setFields] = useState<Record<string, string>>({})
  const [failure, setFailure] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const dirty = displayName.trim() !== user.display_name || email.trim() !== (user.email ?? '')

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setFields({})
    setFailure(null)
    setBusy(true)
    try {
      await updateProfile({ display_name: displayName.trim(), email: email.trim() || null })
      toast.success('Profile saved')
    } catch (error) {
      if (error instanceof ApiError && error.isValidation) setFields(error.fieldErrors)
      else if (error instanceof ApiError && error.code === 'already_exists') setFields({ email: error.message })
      else setFailure(error instanceof Error ? error.message : 'Could not save the profile.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <Card title="Profile" description="How you appear to yourself and, on leaderboards you join, to other users of this server.">
        <form onSubmit={submit} noValidate className="flex max-w-md flex-col gap-3" aria-label="Profile">
          {failure ? <Callout tone="danger">{failure}</Callout> : null}
          <Field label="Display name" error={fields.display_name} hint="Shown instead of your user name. Up to 64 characters.">
            <Input name="display_name" autoComplete="name" maxLength={64} value={displayName} onChange={(event) => setDisplayName(event.target.value)} />
          </Field>
          <Field label="E-mail" error={fields.email} labelAside="Optional" hint="Only stored for your own reference; this server sends no e-mail.">
            <Input name="email" type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} />
          </Field>
          <div>
            <Button type="submit" variant="primary" loading={busy} disabled={!dirty}>
              Save profile
            </Button>
          </div>
        </form>
      </Card>
      <Card title="Account">
        <KeyValueList
          items={[
            { label: 'User name', value: user.username },
            { label: 'Role', value: user.role === 'admin' ? 'Administrator' : 'User' },
            { label: 'Member since', value: user.created_at ? <Time value={user.created_at} format="date" /> : '\u2014' },
            { label: 'Last sign-in', value: user.last_login_at ? <Time value={user.last_login_at} /> : '\u2014' },
          ]}
        />
      </Card>
    </div>
  )
}
