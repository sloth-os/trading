import { useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { useMeta } from '@/app/meta'
import { ApiError } from '@/lib/api/errors'
import type { AuthSession } from '@/lib/api/types'
import { announce } from '@/lib/mutations'
import { useSession } from '@/lib/session'
import { Badge, Button, Callout, Card, Checkbox, DataTable, EmptyState, Field, Input, Time, TrashIcon, useConfirm, useToast, type Column } from '@/ui'

import { PASSWORD_MAY_BE_CHANGED, newPasswordHint } from '../auth/errors'
import { showMessage, useKeptFocus, useRefusedFocus } from '../auth/focus'
import { sessionsKey, tokensKey, useRevokeSession, useSessions } from './api'

/** The first that matches: most browsers also name Chrome or Safari, and on iOS they have marks of their own. */
const BROWSERS: readonly [mark: RegExp, name: string][] = [
  [/Edg(iOS|A)?\//, 'Edge'],
  [/(OPR|OPT)\//, 'Opera'],
  [/SamsungBrowser\//, 'Samsung Internet'],
  [/(Firefox|FxiOS)\//, 'Firefox'],
  [/(Chrome|CriOS)\//, 'Chrome'],
  [/Safari\//, 'Safari'],
]

/** A short, readable name for a user-agent string. Display only. */
export function describeUserAgent(userAgent: string): string {
  if (!userAgent) return 'Unknown device'
  const browser = BROWSERS.find(([mark]) => mark.test(userAgent))?.[1] ?? null
  const system = /Windows/.test(userAgent) ? 'Windows' : /Android/.test(userAgent) ? 'Android' : /iPhone|iPad/.test(userAgent) ? 'iOS' : /Mac OS X/.test(userAgent) ? 'macOS' : /Linux/.test(userAgent) ? 'Linux' : null
  if (browser && system) return `${browser} on ${system}`
  return browser ?? system ?? (userAgent.length > 40 ? `${userAgent.slice(0, 40)}…` : userAgent)
}

function PasswordCard() {
  const { changePassword } = useSession()
  const meta = useMeta()
  const toast = useToast()
  const queryClient = useQueryClient()
  const minLength = meta.data?.password_min_length ?? 10
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [endTokens, setEndTokens] = useState(true)
  const [fields, setFields] = useState<Record<string, string>>({})
  const form = useRefusedFocus(fields)
  const [failure, setFailure] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const errors: Record<string, string> = {}
    if (!current) errors.current_password = 'Enter your current password.'
    if (next.length < minLength) errors.new_password = `Use at least ${minLength} characters.`
    else if (next === current) errors.new_password = 'Choose a password that differs from the current one.'
    if (confirm !== next) errors.confirm = 'The two passwords are not the same.'
    setFields(errors)
    setFailure(null)
    if (Object.keys(errors).length > 0) return
    setBusy(true)
    try {
      const ended = await changePassword(current, next, { keepTokens: !endTokens })
      void queryClient.invalidateQueries({ queryKey: tokensKey })
      void queryClient.invalidateQueries({ queryKey: sessionsKey })
      setCurrent('')
      setNext('')
      setConfirm('')
      setEndTokens(true)
      const parts = [
        ended.revoked_sessions > 0 ? `${ended.revoked_sessions} other ${ended.revoked_sessions === 1 ? 'session' : 'sessions'}` : null,
        ended.revoked_tokens > 0 ? `${ended.revoked_tokens} API ${ended.revoked_tokens === 1 ? 'token' : 'tokens'}` : null,
      ].filter(Boolean)
      toast.success('Password changed', parts.length > 0 ? `Ended: ${parts.join(' and ')}.` : undefined)
    } catch (error) {
      if (error instanceof ApiError && error.code === 'invalid_credentials') setFields({ current_password: 'That is not your current password.' })
      else if (error instanceof ApiError && error.isValidation && Object.keys(error.fieldErrors).length > 0) setFields(error.fieldErrors)
      else if (error instanceof ApiError && error.maybeDone) setFailure(PASSWORD_MAY_BE_CHANGED)
      else setFailure(error instanceof Error ? error.message : 'Could not change the password.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="Password" description="Changing your password signs out every other session.">
      <form ref={form} onSubmit={submit} noValidate className="flex max-w-md flex-col gap-3" aria-label="Change password">
        <Field label="Current password" error={fields.current_password} required>
          <Input name="current_password" type="password" autoComplete="current-password" value={current} onChange={(event) => setCurrent(event.target.value)} />
        </Field>
        <Field label="New password" error={fields.new_password} required hint={newPasswordHint(minLength)}>
          <Input name="new_password" type="password" autoComplete="new-password" value={next} onChange={(event) => setNext(event.target.value)} />
        </Field>
        <Field label="Repeat new password" error={fields.confirm} required>
          <Input name="confirm" type="password" autoComplete="new-password" value={confirm} onChange={(event) => setConfirm(event.target.value)} />
        </Field>
        <Checkbox
          label="End all API tokens"
          description="Scripts that use them need new ones. Clear this only if you are sure that nobody else has a token of yours."
          checked={endTokens}
          onCheckedChange={(checked) => setEndTokens(checked === true)}
        />
        {failure ? (
          <div ref={showMessage}>
            <Callout tone="danger">{failure}</Callout>
          </div>
        ) : null}
        <div>
          <Button type="submit" variant="primary" loading={busy}>
            Change password
          </Button>
        </div>
      </form>
    </Card>
  )
}

const SESSION_COLUMNS: Column<AuthSession>[] = [
  {
    id: 'device',
    header: 'Device',
    cell: (row) => (
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="font-medium text-fg" title={row.user_agent}>
          {describeUserAgent(row.user_agent)}
        </span>
        {row.current ? <Badge tone="accent">This session</Badge> : null}
      </div>
    ),
  },
  { id: 'ip', header: 'Address', hideBelow: 'md', nowrap: true, cell: (row) => <span className="tnum font-mono text-xs">{row.ip || '\u2014'}</span> },
  { id: 'seen', header: 'Last active', nowrap: true, sortValue: (row) => row.last_seen_at, cell: (row) => <Time value={row.last_seen_at} format="relative" /> },
  { id: 'created', header: 'Signed in', hideBelow: 'lg', nowrap: true, times: true, sortValue: (row) => row.created_at, cell: (row) => <Time value={row.created_at} /> },
  { id: 'expires', header: 'Expires', hideBelow: 'lg', nowrap: true, times: true, cell: (row) => <Time value={row.expires_at} /> },
]

function SessionsCard() {
  const sessions = useSessions()
  const revoke = useRevokeSession()
  const confirm = useConfirm()
  const toast = useToast()
  const list = useKeptFocus<HTMLDivElement>()

  const onRevoke = async (session: AuthSession) => {
    const ok = await confirm({
      title: 'Sign out this session?',
      description: `${describeUserAgent(session.user_agent)}${session.ip ? ` at ${session.ip}` : ''} will have to sign in again.`,
      confirmLabel: 'Sign out session',
      tone: 'danger',
    })
    if (!ok) return
    announce(revoke.mutateAsync(session.id), {
      onSuccess: () => toast.success('Session signed out'),
      onError: (error) => toast.error('Could not sign out the session', error),
    })
  }

  return (
    <Card title="Sessions" description="Browsers that are signed in to your account. Sign out any you do not recognize, then change your password." flush>
      <div ref={list}>
        <DataTable
          caption="Sessions"
          columns={SESSION_COLUMNS}
          rows={sessions.data}
          rowKey={(row) => row.id}
          loading={sessions.isPending}
          refreshing={sessions.isFetching && !sessions.isPending}
          error={sessions.error}
          onRetry={() => void sessions.refetch()}
          defaultSort={{ columnId: 'seen', direction: 'desc' }}
          rowLabel={(row) => describeUserAgent(row.user_agent)}
          rowActions={(row) => (row.current ? [] : [{ label: 'Sign out session', icon: <TrashIcon size={14} />, tone: 'danger', onSelect: () => void onRevoke(row) }])}
          empty={<EmptyState compact title="No sessions" />}
          skeletonRows={2}
        />
      </div>
    </Card>
  )
}

export function SecuritySection() {
  return (
    <div className="flex flex-col gap-4">
      <PasswordCard />
      <SessionsCard />
    </div>
  )
}
