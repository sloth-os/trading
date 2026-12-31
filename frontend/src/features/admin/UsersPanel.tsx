/** Users and roles: search, change a role, disable or enable, set a token allowance, end sessions, reset a password. */
import { useState, type FormEvent } from 'react'

import { useDebounce, useSession } from '@/lib/hooks'
import { counted, formatCompact } from '@/lib/format'
import { useKept } from '@/lib/kept'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, CopyButton, DataTable, Dialog, EmptyState, Field, Input, SearchIcon, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { DoneButton } from '../auth/DoneButton'
import { ConfirmWithPassword } from '../auth/PasswordAgain'
import { useAdminUsers, useUserMutations, type AdminUser, type PasswordReset } from './api'
import { wholeNumber } from './settingsForm'

function LimitDialog({ user, defaultLimit, onClose }: { user: AdminUser; defaultLimit: number | null; onClose: () => void }) {
  const standard = defaultLimit === null ? '' : ` (${defaultLimit === 0 ? 'no limit' : defaultLimit.toLocaleString('en-US')})`
  const { update } = useUserMutations()
  const toast = useToast()
  const [text, setText] = useState(user.llm_daily_token_limit === null ? '' : String(user.llm_daily_token_limit))
  const [error, setError] = useState<string | null>(null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    const value = wholeNumber(text)
    if (value === null && text.trim() !== '') {
      setError('Enter a whole number of tokens, or leave the field empty for the server default.')
      return
    }
    announce(update.mutateAsync({ id: user.id, changes: { llm_daily_token_limit: value } }, { onSuccess: onClose }), {
      onSuccess: () => toast.success(`Allowance of ${user.username} saved`),
      onError: (failure) => toast.error('Could not save the allowance', failure),
    })
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="sm"
      title={`Daily token allowance of ${user.username}`}
      description="How many tokens this user may spend per day on shared model providers. Their own providers are never metered."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form="user-limit" variant="primary" loading={update.isPending}>
            Save
          </Button>
        </>
      }
    >
      <form id="user-limit" onSubmit={submit} noValidate>
        <Field label="Tokens per day" error={error} hint={`Empty uses the server default${standard}. 0 blocks shared providers for this user.`}>
          <Input inputMode="numeric" value={text} autoFocus onChange={(event) => setText(event.target.value)} />
        </Field>
      </form>
    </Dialog>
  )
}

/** Shows the temporary password, once: it cannot be asked for again. */
function TemporaryPasswordDialog({ user, reset, onClose }: { user: AdminUser; reset: PasswordReset; onClose: () => void }) {
  return (
    <Dialog
      open
      modalOnly
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title={`Temporary password of ${user.username}`}
      footer={<DoneButton onDone={onClose} />}
    >
      <div className="flex flex-col gap-3">
        <Callout tone="warning" title="Copy the password now">
          It is shown only this once. If it is lost, reset the password again.
        </Callout>
        <Field label="Temporary password">
          <Input readOnly value={reset.temporary_password} className="font-mono" onFocus={(event) => event.target.select()} />
        </Field>
        <div>
          <CopyButton text={reset.temporary_password} label="Copy password" />
        </div>
        <p className="text-sm">
          Valid until <Time value={reset.expires_at} />. Give it to {user.username} in a way nobody else can read. After signing in they have to choose a new password.
        </p>
        <p className="text-sm text-muted">
          Ended: {counted(reset.revoked_sessions, 'session')} and {counted(reset.revoked_tokens, 'API token')}.
        </p>
        {user.status === 'disabled' ? <Callout tone="info">This account is disabled. Enable it, or {user.username} cannot sign in.</Callout> : null}
      </div>
    </Dialog>
  )
}

function passwordNote(row: AdminUser) {
  if (!row.must_change_password || !row.temporary_password_expires_at) return null
  if (new Date(row.temporary_password_expires_at).getTime() <= Date.now()) return <span className="text-xs text-muted">Temporary password expired</span>
  return (
    <span className="text-xs text-muted">
      Temporary password until <Time value={row.temporary_password_expires_at} />
    </span>
  )
}

export function UsersPanel({ defaultLimit = null }: { defaultLimit?: number | null }) {
  const { user: me } = useSession()
  const toast = useToast()
  const confirm = useConfirm()
  const [search, setSearch] = useKept('users: search', '')
  const q = useDebounce(search.trim(), 300)
  const pager = useCursorPagination('users', 50)
  const users = useAdminUsers({ q, cursor: pager.cursor, limit: pager.limit })
  const { update, revokeSessions, resetPassword } = useUserMutations()
  const [limitFor, setLimitFor] = useState<AdminUser | null>(null)
  const [promoting, setPromoting] = useState<AdminUser | null>(null)
  const [resetting, setResetting] = useState<AdminUser | null>(null)
  const [passwordReset, setPasswordReset] = useState<{ user: AdminUser; reset: PasswordReset } | null>(null)

  const promote = async (row: AdminUser, password: string) => {
    await update.mutateAsync({ id: row.id, changes: { role: 'admin', current_password: password } })
    update.reset() // forgets the password
    toast.success(`${row.username} is now an administrator`)
  }
  const demote = async (row: AdminUser) => {
    const ok = await confirm({ title: `Remove administrator rights from ${row.username}?`, description: 'The user keeps their account and data.', confirmLabel: 'Remove rights', tone: 'danger' })
    if (!ok) return
    announce(update.mutateAsync({ id: row.id, changes: { role: 'user' } }), { onSuccess: () => toast.success(`${row.username} is now a regular user`), onError: (error) => toast.error('Could not change the role', error) })
  }
  const setStatus = async (row: AdminUser, status: 'active' | 'disabled') => {
    if (status === 'disabled') {
      const ok = await confirm({ title: `Disable ${row.username}?`, description: 'The user is signed out everywhere and cannot sign in. Their work in progress is canceled, and their agents and bots stop running. Their data is kept.', confirmLabel: 'Disable user', tone: 'danger' })
      if (!ok) return
    }
    announce(update.mutateAsync({ id: row.id, changes: { status } }), { onSuccess: () => toast.success(status === 'disabled' ? `${row.username} disabled` : `${row.username} enabled`), onError: (error) => toast.error('Could not change the user', error) })
  }
  const signOut = async (row: AdminUser) => {
    const ok = await confirm({ title: `Sign ${row.username} out everywhere?`, description: 'All browser sessions of the user end. API tokens keep working.', confirmLabel: 'End sessions', tone: 'danger' })
    if (!ok) return
    announce(revokeSessions.mutateAsync(row.id), { onSuccess: () => toast.success(`Sessions of ${row.username} ended`), onError: (error) => toast.error('Could not end the sessions', error) })
  }
  const onResetPassword = async (row: AdminUser, password: string) => {
    await resetPassword.mutateAsync({ id: row.id, password }, { onSuccess: (reset) => setPasswordReset({ user: row, reset }) })
  }
  const closePasswordReset = () => {
    setPasswordReset(null)
    resetPassword.reset() // forgets the answer
  }

  const columns: Column<AdminUser>[] = [
    {
      id: 'user',
      header: 'User',
      cell: (row) => (
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-1.5 font-medium">
            {row.username}
            {row.id === me?.id ? <Badge tone="accent">You</Badge> : null}
          </p>
          <p className="text-xs text-muted">{[row.display_name, row.email].filter(Boolean).join(' · ') || 'No display name'}</p>
        </div>
      ),
      narrow: (row) => (row.role === 'admin' ? 'Administrator' : null),
    },
    { id: 'role', header: 'Role', hideBelow: 'md', cell: (row) => <Badge tone={row.role === 'admin' ? 'info' : 'neutral'}>{row.role === 'admin' ? 'Administrator' : 'User'}</Badge> },
    {
      id: 'status',
      header: 'Status',
      cell: (row) => (
        <span className="flex flex-col items-start gap-0.5">
          <Badge tone={row.status === 'active' ? 'success' : 'danger'} icon>
            {row.status === 'active' ? 'Active' : 'Disabled'}
          </Badge>
          {row.locked_until && new Date(row.locked_until).getTime() > Date.now() ? (
            <span className="text-xs text-muted">
              Locked for unknown browsers until <Time value={row.locked_until} />
            </span>
          ) : null}
          {passwordNote(row)}
        </span>
      ),
    },
    { id: 'limit', header: 'Daily tokens (shared)', align: 'right', hideBelow: 'md', cell: (row) => (row.llm_daily_token_limit === null ? <span className="text-muted">Default</span> : row.llm_daily_token_limit === 0 ? 'None' : formatCompact(row.llm_daily_token_limit)) },
    { id: 'created', header: 'Joined', hideBelow: 'lg', nowrap: true, cell: (row) => <Time value={row.created_at} format="date" /> },
    { id: 'login', header: 'Last sign-in', hideBelow: 'md', nowrap: true, cell: (row) => (row.last_login_at ? <Time value={row.last_login_at} format="relative" /> : <span className="text-muted">Never</span>) },
  ]

  return (
    <Card
      title="Users"
      description="Everyone with an account on this server. You cannot change your own role, disable yourself or reset your own password here."
      actions={
        <div className="w-56">
          <Input
            aria-label="Search users"
            placeholder="Search by name"
            prefix={<SearchIcon size={14} />}
            controlSize="sm"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value)
              pager.reset()
            }}
          />
        </div>
      }
      flush
    >
      <DataTable
        caption="Users"
        phoneBelow={42}
        columns={columns}
        rows={users.data?.items}
        rowKey={(row) => row.id}
        loading={users.isPending}
        refreshing={users.isFetching && !users.isPending}
        error={users.error}
        onRetry={() => void users.refetch()}
        empty={<EmptyState compact title={q ? `No user matches “${q}”` : 'No users'} />}
        rowLabel={(row) => row.username}
        rowActions={(row) => {
          const self = row.id === me?.id
          return [
            { label: row.role === 'admin' ? 'Remove administrator rights' : 'Make administrator', disabled: self, onSelect: () => (row.role === 'admin' ? void demote(row) : setPromoting(row)) },
            { label: 'Set daily token allowance', onSelect: () => setLimitFor(row) },
            { label: 'Sign out everywhere', onSelect: () => void signOut(row) },
            { label: 'Reset password', disabled: self || resetPassword.isPending, onSelect: () => setResetting(row) },
            row.status === 'active' ? { label: 'Disable', tone: 'danger' as const, disabled: self, onSelect: () => void setStatus(row, 'disabled') } : { label: 'Enable', disabled: self, onSelect: () => void setStatus(row, 'active') },
          ]
        }}
        pagination={pager.bind(users.data, users.isFetching)}
      />
      {limitFor ? <LimitDialog user={limitFor} defaultLimit={defaultLimit} onClose={() => setLimitFor(null)} /> : null}
      {promoting ? (
        <ConfirmWithPassword
          title={`Make ${promoting.username} an administrator?`}
          description="Administrators manage users, invites, shared model providers and server limits."
          confirmLabel="Make administrator"
          reason="Shows that it is you who gives these rights, not somebody at your unlocked screen."
          onConfirm={(password) => promote(promoting, password)}
          onClose={() => setPromoting(null)}
        />
      ) : null}
      {resetting ? (
        <ConfirmWithPassword
          title={`Reset the password of ${resetting.username}?`}
          description={`${resetting.username} gets a temporary password, valid for 72 hours, and has to choose a new one after signing in. The current password stops working, every session ends and all API tokens are revoked. Accounts, strategies, bots and agents stay as they are.`}
          confirmLabel="Reset password"
          reason="A temporary password opens the account, so the server makes sure that it is you who asks."
          unsure="The password may have been reset all the same. Then the old one no longer works, and the temporary one cannot be shown any more: reset the password once more."
          onConfirm={(password) => onResetPassword(resetting, password)}
          onClose={() => setResetting(null)}
        />
      ) : null}
      {passwordReset ? <TemporaryPasswordDialog user={passwordReset.user} reset={passwordReset.reset} onClose={closePasswordReset} /> : null}
    </Card>
  )
}
