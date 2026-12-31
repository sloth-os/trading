/** Invitations: create a code for one or more accounts (shown once), see who used which, revoke the open ones. */
import { useState, type FormEvent } from 'react'

import { useMeta } from '@/app/meta'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Card, CopyButton, DataTable, Dialog, EmptyState, Field, Input, NumberInput, PlusIcon, Select, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { DoneButton } from '../auth/DoneButton'
import { useKeptFocus } from '../auth/focus'
import { useInviteMutations, useInvites, useInviteUses, type CreatedInvite, type Invite, type InviteUse } from './api'

/** The most accounts one invitation can be for (a rule of the server). */
const MAX_ACCOUNTS = 500

const EXPIRY_OPTIONS = [
  { value: '24', label: '1 day' },
  { value: '72', label: '3 days' },
  { value: '168', label: '7 days' },
  { value: '720', label: '30 days' },
] as const

/** Where the invited person registers; the code is filled in from the link. */
export function inviteLink(code: string, origin: string = window.location.origin): string {
  return `${origin}/register?invite=${encodeURIComponent(code)}`
}

function stateBadge(invite: Invite) {
  switch (invite.state) {
    case 'active':
      return <Badge tone="success">Open</Badge>
    case 'used':
      return <Badge tone="info">Used up</Badge>
    case 'revoked':
      return <Badge tone="danger">Revoked</Badge>
    case 'expired':
      return <Badge tone="warning">Expired</Badge>
    default:
      return <Badge>{invite.state}</Badge>
  }
}

function CreateDialog({ onClose }: { onClose: () => void }) {
  const { create } = useInviteMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [note, setNote] = useState('')
  const [accounts, setAccounts] = useState('1')
  const [hours, setHours] = useState<(typeof EXPIRY_OPTIONS)[number]['value']>('168')
  const [created, setCreated] = useState<CreatedInvite | null>(null)
  const count = Number(accounts)
  const countError = accounts === '' || !Number.isInteger(count) || count < 1 || count > MAX_ACCOUNTS ? `Enter a whole number from 1 to ${MAX_ACCOUNTS}.` : undefined
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (countError) return
    announce(create.mutateAsync({ note: note.trim(), expires_in_hours: Number(hours), max_uses: count }), {
      onSuccess: (invite) => {
        setCreated(invite)
        whenGone(() => toast.toast({ tone: 'warning', title: 'An invitation was created', description: 'You had closed the dialog, so its code was not shown. Revoke the invitation if you do not need it.' }))(invite)
      },
      onError: (error) => toast.error('Could not create the invitation', error, 'The invitation may have been created, and its code cannot be shown any more. Look at the list and revoke it before you create another.'),
    })
  }
  return (
    <Dialog
      open
      modalOnly={created !== null}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="md"
      title={created ? 'Invitation created' : 'New invitation'}
      description={created ? undefined : 'With an invitation people can register while registration is by invitation.'}
      footer={
        created ? (
          <DoneButton onDone={onClose} />
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button type="submit" form="new-invite" variant="primary" loading={create.isPending} disabled={countError !== undefined}>
              Create invitation
            </Button>
          </>
        )
      }
    >
      {created ? (
        <div className="flex flex-col gap-3">
          <Callout tone="warning" title="Copy the code now">
            It is shown only this once. If it is lost, revoke the invitation and create a new one.
            {created.max_uses > 1 ? ` Give the same code or link to everybody: ${created.max_uses} accounts can be made with it.` : null}
          </Callout>
          <Field label="Invitation code">
            <Input readOnly value={created.code} className="font-mono" onFocus={(event) => event.target.select()} />
          </Field>
          <Field label="Registration link">
            <Input readOnly value={inviteLink(created.code)} className="font-mono" onFocus={(event) => event.target.select()} />
          </Field>
          <div className="flex flex-wrap gap-2">
            <CopyButton text={created.code} label="Copy code" />
            <CopyButton text={inviteLink(created.code)} label="Copy link" />
          </div>
        </div>
      ) : (
        <form id="new-invite" onSubmit={submit} noValidate className="flex flex-col gap-3">
          <Field label="Note" labelAside="optional" hint="For you: who the invitation is for.">
            <Input value={note} maxLength={200} autoFocus onChange={(event) => setNote(event.target.value)} />
          </Field>
          <Field label="For how many accounts?" hint="A whole class can register with the same code." error={countError}>
            <NumberInput value={accounts} onValueChange={setAccounts} maxDecimals={0} step="1" min="1" max={String(MAX_ACCOUNTS)} />
          </Field>
          <Field label="Valid for">
            <Select options={EXPIRY_OPTIONS} value={hours} onValueChange={setHours} />
          </Field>
        </form>
      )}
    </Dialog>
  )
}

const nameOf = (invite: Invite) => invite.note || `invitation ${invite.id}`

function UsesDialog({ invite, onClose }: { invite: Invite; onClose: () => void }) {
  const pager = useCursorPagination(null, 50)
  const uses = useInviteUses(invite.id, { cursor: pager.cursor, limit: pager.limit })
  const everything = uses.data !== undefined && pager.cursor === undefined && !uses.data.next_cursor
  const missing = everything ? invite.uses - uses.data.items.length : 0
  const columns: Column<InviteUse>[] = [
    { id: 'user', header: 'User', cell: (row) => <span className="font-medium">{row.username}</span> },
    { id: 'name', header: 'Display name', hideBelow: 'md', cell: (row) => row.display_name },
    { id: 'created', header: 'Registered', nowrap: true, times: true, cell: (row) => <Time value={row.created_at} /> },
  ]
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="lg"
      title="Who used this invitation"
      description={`${nameOf(invite)}: ${invite.uses} of ${invite.max_uses} ${invite.max_uses === 1 ? 'account' : 'accounts'} made.`}
      footer={<Button onClick={onClose}>Close</Button>}
    >
      <div className="flex flex-col gap-3">
        <DataTable
          caption="Accounts made with this invitation"
          columns={columns}
          rows={uses.data?.items}
          rowKey={(row) => row.user_id}
          loading={uses.isPending}
          refreshing={uses.isFetching && !uses.isPending}
          error={uses.error}
          onRetry={() => void uses.refetch()}
          empty={<EmptyState compact title="Nobody to show" />}
          pagination={pager.bind(uses.data, uses.isFetching)}
        />
        {missing > 0 ? (
          <p className="text-xs text-muted">
            {missing === 1 ? 'One account is' : `${missing} accounts are`} not in the list: deleted since, or made before the server kept it.
          </p>
        ) : null}
      </div>
    </Dialog>
  )
}

export function InvitesPanel() {
  const meta = useMeta()
  const pager = useCursorPagination('invitations', 50)
  const invites = useInvites({ cursor: pager.cursor, limit: pager.limit })
  const { revoke } = useInviteMutations()
  const confirm = useConfirm()
  const toast = useToast()
  const [creating, setCreating] = useState(false)
  const [shown, setShown] = useState<Invite | null>(null)
  const list = useKeptFocus<HTMLDivElement>()

  const onRevoke = async (invite: Invite) => {
    const ok = await confirm({ title: 'Revoke this invitation?', description: invite.note ? `“${invite.note}” can no longer be used to register.` : 'The code can no longer be used to register.', confirmLabel: 'Revoke invitation', tone: 'danger' })
    if (!ok) return
    announce(revoke.mutateAsync(invite.id), { onSuccess: () => toast.success('Invitation revoked'), onError: (error) => toast.error('Could not revoke the invitation', error) })
  }

  const columns: Column<Invite>[] = [
    {
      id: 'note',
      header: 'Note',
      cell: (row) => row.note || <span className="text-muted">No note</span>,
      narrow: (row) => (row.expires_at ? <>Expires <Time value={row.expires_at} /></> : 'Never expires'),
    },
    { id: 'state', header: 'State', cell: stateBadge },
    { id: 'uses', header: 'Used', align: 'right', nowrap: true, cell: (row) => `${row.uses} of ${row.max_uses}` },
    { id: 'created', header: 'Created', nowrap: true, hideBelow: 'md', cell: (row) => <Time value={row.created_at} format="date" /> },
    { id: 'expires', header: 'Expires', nowrap: true, times: true, hideBelow: 'md', cell: (row) => (row.expires_at ? <Time value={row.expires_at} /> : <span className="text-muted">Never</span>) },
  ]

  return (
    <div ref={list} className="flex flex-col gap-4">
      {meta.data && meta.data.registration_mode !== 'invite' ? (
        <Callout tone="info" title={meta.data.registration_mode === 'open' ? 'Registration is open' : 'Registration is closed'}>
          {meta.data.registration_mode === 'open' ? 'Anyone who reaches this server can register without a code.' : 'Nobody can register, with or without a code.'} Invitations are needed only when registration is by invitation; change the mode under Registration and limits.
        </Callout>
      ) : null}
      <Card
        title="Invitations"
        description="Each code is good for the number of accounts it was made for. Codes are stored hashed and cannot be shown again."
        actions={
          <Button size="sm" variant="primary" leftIcon={<PlusIcon size={14} />} onClick={() => setCreating(true)}>
            New invitation
          </Button>
        }
        flush
      >
        <DataTable
          caption="Invitations"
          columns={columns}
          rows={invites.data?.items}
          rowKey={(row) => row.id}
          loading={invites.isPending}
          refreshing={invites.isFetching && !invites.isPending}
          error={invites.error}
          onRetry={() => void invites.refetch()}
          empty={<EmptyState compact title="No invitations yet" description="Create one to let someone register." />}
          rowLabel={nameOf}
          rowActions={(row) => [
            ...(row.uses > 0 ? [{ label: 'Who used it', onSelect: () => setShown(row) }] : []),
            ...(row.state === 'active' ? [{ label: 'Revoke', tone: 'danger' as const, onSelect: () => void onRevoke(row) }] : []),
          ]}
          pagination={pager.bind(invites.data, invites.isFetching)}
        />
      </Card>
      {creating ? <CreateDialog onClose={() => setCreating(false)} /> : null}
      {shown ? <UsesDialog invite={shown} onClose={() => setShown(null)} /> : null}
    </div>
  )
}
