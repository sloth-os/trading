/** Invitations: create a single-use code (shown once), see who used which, revoke the unused ones. */
import { useState, type FormEvent } from 'react'

import { useMeta } from '@/app/meta'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, CopyButton, DataTable, Dialog, EmptyState, Field, Input, PlusIcon, Select, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { useInviteMutations, useInvites, type CreatedInvite, type Invite } from './api'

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
      return <Badge tone="info">Used</Badge>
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
  const [note, setNote] = useState('')
  const [hours, setHours] = useState<(typeof EXPIRY_OPTIONS)[number]['value']>('168')
  const [created, setCreated] = useState<CreatedInvite | null>(null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    announce(create.mutateAsync({ note: note.trim(), expires_in_hours: Number(hours) }), { onSuccess: setCreated, onError: (error) => toast.error('Could not create the invitation', error) })
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="md"
      title={created ? 'Invitation created' : 'New invitation'}
      description={created ? undefined : 'An invitation lets one person register while registration is by invitation.'}
      footer={
        created ? (
          <Button variant="primary" onClick={onClose}>
            Done
          </Button>
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button type="submit" form="new-invite" variant="primary" loading={create.isPending}>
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
          <Field label="Valid for">
            <Select options={EXPIRY_OPTIONS} value={hours} onValueChange={setHours} />
          </Field>
        </form>
      )}
    </Dialog>
  )
}

export function InvitesPanel() {
  const meta = useMeta()
  const pager = useCursorPagination(50)
  const invites = useInvites({ cursor: pager.cursor, limit: pager.limit })
  const { revoke } = useInviteMutations()
  const confirm = useConfirm()
  const toast = useToast()
  const [creating, setCreating] = useState(false)

  const onRevoke = async (invite: Invite) => {
    const ok = await confirm({ title: 'Revoke this invitation?', description: invite.note ? `“${invite.note}” can no longer be used to register.` : 'The code can no longer be used to register.', confirmLabel: 'Revoke invitation', tone: 'danger' })
    if (!ok) return
    announce(revoke.mutateAsync(invite.id), { onSuccess: () => toast.success('Invitation revoked'), onError: (error) => toast.error('Could not revoke the invitation', error) })
  }

  const columns: Column<Invite>[] = [
    { id: 'note', header: 'Note', cell: (row) => (row.note ? row.note : <span className="text-muted">No note</span>) },
    { id: 'state', header: 'State', cell: stateBadge },
    { id: 'uses', header: 'Used', align: 'right', cell: (row) => `${row.uses} of ${row.max_uses}` },
    { id: 'created', header: 'Created', nowrap: true, hideBelow: 'md', cell: (row) => <Time value={row.created_at} format="date" /> },
    { id: 'expires', header: 'Expires', nowrap: true, times: true, cell: (row) => (row.expires_at ? <Time value={row.expires_at} /> : <span className="text-muted">Never</span>) },
  ]

  return (
    <div className="flex flex-col gap-4">
      {meta.data && meta.data.registration_mode !== 'invite' ? (
        <Callout tone="info" title={meta.data.registration_mode === 'open' ? 'Registration is open' : 'Registration is closed'}>
          {meta.data.registration_mode === 'open' ? 'Anyone who reaches this server can register without a code.' : 'Nobody can register, with or without a code.'} Invitations are needed only when registration is by invitation; change the mode under Registration and limits.
        </Callout>
      ) : null}
      <Card
        title="Invitations"
        description="Each code registers one person. Codes are stored hashed and cannot be shown again."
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
          rowLabel={(row) => row.note || `invitation ${row.id}`}
          rowActions={(row) => (row.state === 'active' ? [{ label: 'Revoke', tone: 'danger' as const, onSelect: () => void onRevoke(row) }] : [])}
          pagination={pager.bind(invites.data, invites.isFetching)}
        />
      </Card>
      {creating ? <CreateDialog onClose={() => setCreating(false)} /> : null}
    </div>
  )
}
