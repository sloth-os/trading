/** Users and roles: search, change a role, disable or enable, set a token allowance, end sessions. */
import { useState, type FormEvent } from 'react'

import { useDebounce, useSession } from '@/lib/hooks'
import { formatCompact } from '@/lib/format'
import { Badge, Button, Card, DataTable, Dialog, EmptyState, Field, Input, SearchIcon, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { useAdminUsers, useUserMutations, type AdminUser } from './api'

function LimitDialog({ user, defaultLimit, onClose }: { user: AdminUser; defaultLimit: number | null; onClose: () => void }) {
  const { update } = useUserMutations()
  const toast = useToast()
  const [text, setText] = useState(user.llm_daily_token_limit === null ? '' : String(user.llm_daily_token_limit))
  const [error, setError] = useState<string | null>(null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    const trimmed = text.trim()
    const value = Number(trimmed)
    if (trimmed !== '' && (!Number.isInteger(value) || value < 0)) {
      setError('Enter a whole number of tokens, or leave the field empty for the server default.')
      return
    }
    update.mutate({ id: user.id, changes: { llm_daily_token_limit: trimmed === '' ? null : value } }, { onSuccess: () => { toast.success(`Allowance of ${user.username} saved`); onClose() }, onError: (failure) => toast.error('Could not save the allowance', failure) })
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
        <Field label="Tokens per day" error={error} hint={`Empty uses the server default${defaultLimit !== null ? ` (${defaultLimit.toLocaleString('en-US')})` : ''}. 0 blocks shared providers for this user.`}>
          <Input inputMode="numeric" value={text} autoFocus onChange={(event) => setText(event.target.value)} />
        </Field>
      </form>
    </Dialog>
  )
}

export function UsersPanel({ defaultLimit = null }: { defaultLimit?: number | null }) {
  const { user: me } = useSession()
  const toast = useToast()
  const confirm = useConfirm()
  const [search, setSearch] = useState('')
  const q = useDebounce(search.trim(), 300)
  const pager = useCursorPagination(50)
  const users = useAdminUsers({ q, cursor: pager.cursor, limit: pager.limit })
  const { update, revokeSessions } = useUserMutations()
  const [limitFor, setLimitFor] = useState<AdminUser | null>(null)

  const setRole = async (row: AdminUser, role: 'admin' | 'user') => {
    const ok = await confirm(
      role === 'admin'
        ? { title: `Make ${row.username} an administrator?`, description: 'Administrators manage users, invites, shared model providers and server limits.', confirmLabel: 'Make administrator', tone: 'danger' }
        : { title: `Remove administrator rights from ${row.username}?`, description: 'The user keeps their account and data.', confirmLabel: 'Remove rights', tone: 'danger' },
    )
    if (!ok) return
    update.mutate({ id: row.id, changes: { role } }, { onSuccess: () => toast.success(role === 'admin' ? `${row.username} is now an administrator` : `${row.username} is now a regular user`), onError: (error) => toast.error('Could not change the role', error) })
  }
  const setStatus = async (row: AdminUser, status: 'active' | 'disabled') => {
    if (status === 'disabled') {
      const ok = await confirm({ title: `Disable ${row.username}?`, description: 'The user is signed out everywhere and cannot sign in. Their agents and bots stop running. Their data is kept.', confirmLabel: 'Disable user', tone: 'danger' })
      if (!ok) return
    }
    update.mutate({ id: row.id, changes: { status } }, { onSuccess: () => toast.success(status === 'disabled' ? `${row.username} disabled` : `${row.username} enabled`), onError: (error) => toast.error('Could not change the user', error) })
  }
  const signOut = async (row: AdminUser) => {
    const ok = await confirm({ title: `Sign ${row.username} out everywhere?`, description: 'All browser sessions of the user end. API tokens keep working.', confirmLabel: 'End sessions', tone: 'danger' })
    if (!ok) return
    revokeSessions.mutate(row.id, { onSuccess: () => toast.success(`Sessions of ${row.username} ended`), onError: (error) => toast.error('Could not end the sessions', error) })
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
          <p className="truncate text-xs text-muted">{[row.display_name, row.email].filter(Boolean).join(' · ') || 'No display name'}</p>
        </div>
      ),
    },
    { id: 'role', header: 'Role', cell: (row) => <Badge tone={row.role === 'admin' ? 'info' : 'neutral'}>{row.role === 'admin' ? 'Administrator' : 'User'}</Badge> },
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
              Locked until <Time value={row.locked_until} />
            </span>
          ) : null}
        </span>
      ),
    },
    { id: 'limit', header: 'Daily tokens (shared)', align: 'right', hideBelow: 'md', cell: (row) => (row.llm_daily_token_limit === null ? <span className="text-muted">Default</span> : formatCompact(row.llm_daily_token_limit)) },
    { id: 'created', header: 'Joined', hideBelow: 'lg', nowrap: true, cell: (row) => <Time value={row.created_at} format="date" /> },
    { id: 'login', header: 'Last sign-in', hideBelow: 'md', nowrap: true, cell: (row) => (row.last_login_at ? <Time value={row.last_login_at} format="relative" /> : <span className="text-muted">Never</span>) },
  ]

  return (
    <Card
      title="Users"
      description="Everyone with an account on this server. You cannot change your own role or disable yourself."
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
            { label: row.role === 'admin' ? 'Remove administrator rights' : 'Make administrator', disabled: self, onSelect: () => void setRole(row, row.role === 'admin' ? 'user' : 'admin') },
            { label: 'Set daily token allowance', onSelect: () => setLimitFor(row) },
            { label: 'Sign out everywhere', onSelect: () => void signOut(row) },
            row.status === 'active' ? { label: 'Disable', tone: 'danger' as const, disabled: self, onSelect: () => void setStatus(row, 'disabled') } : { label: 'Enable', disabled: self, onSelect: () => void setStatus(row, 'active') },
          ]
        }}
        pagination={pager.bind(users.data, users.isFetching)}
      />
      {limitFor ? <LimitDialog user={limitFor} defaultLimit={defaultLimit} onClose={() => setLimitFor(null)} /> : null}
    </Card>
  )
}
