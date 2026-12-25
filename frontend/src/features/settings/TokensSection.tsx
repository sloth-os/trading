import { useState, type FormEvent } from 'react'

import { ApiError, errorMessage } from '@/lib/api/errors'
import { TOKEN_SCOPES, type ApiToken, type CreatedApiToken, type TokenScope } from '@/lib/api/types'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Card, Checkbox, CodeBlock, DataTable, Dialog, EmptyState, Field, Input, KeyIcon, PlusIcon, Select, Time, TrashIcon, revealInDialog, useConfirm, useToast, type Column } from '@/ui'

import { DoneButton } from '../auth/DoneButton'
import { useKeptFocus, useRefusedFocus } from '../auth/focus'
import { PasswordAgainField, passwordProblem } from '../auth/PasswordAgain'
import { useCreateToken, useRevokeToken, useTokens } from './api'

export const SCOPE_HELP: Record<TokenScope, { label: string; description: string }> = {
  read: { label: 'Read', description: 'Read your data: market data, accounts, orders, strategies, results. Always included.' },
  trade: { label: 'Trade', description: 'Place, change and cancel simulated orders; manage accounts and worlds.' },
  quant: { label: 'Quant', description: 'Create strategies, run backtests and optimizations, manage bots (with Trade).' },
  ai: { label: 'AI', description: 'Run analyses, chat with the copilot and manage agents (uses your model quota).' },
}

const MAYBE_CREATED = 'The token may have been created, and it cannot be shown any more. Look at the list and revoke it before you create another.'
const EXPIRY_OPTIONS = [
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
  { value: '365', label: '1 year' },
  { value: 'never', label: 'No expiry' },
] as const
type Expiry = (typeof EXPIRY_OPTIONS)[number]['value']

const SOON_MS = 7 * 86_400_000

function Expires({ at }: { at: string | null }) {
  if (!at) return <span className="text-muted">Never</span>
  const left = new Date(at).getTime() - Date.now()
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <Time value={at} format="date" />
      {left <= 0 ? <Badge tone="danger">Ended</Badge> : left <= SOON_MS ? <Badge tone="warning">Ends soon</Badge> : null}
    </span>
  )
}

const COLUMNS: Column<ApiToken>[] = [
  {
    id: 'name',
    header: 'Name',
    sortValue: (row) => row.name,
    cell: (row) => (
      <div className="min-w-0">
        <p className="font-medium text-fg">{row.name}</p>
        <p className="font-mono text-xs text-muted">{row.prefix}…</p>
      </div>
    ),
    narrow: (row) => (row.last_used_at ? <>Used <Time value={row.last_used_at} format="relative" /></> : 'Never used'),
  },
  {
    id: 'scopes',
    header: 'Scopes',
    cell: (row) => (
      <span className="flex flex-wrap gap-1">
        {row.scopes.map((scope) => (
          <Badge key={scope}>{SCOPE_HELP[scope as TokenScope]?.label ?? scope}</Badge>
        ))}
      </span>
    ),
  },
  { id: 'created', header: 'Created', hideBelow: 'md', nowrap: true, sortValue: (row) => row.created_at, cell: (row) => <Time value={row.created_at} format="date" /> },
  { id: 'used', header: 'Last used', hideBelow: 'md', nowrap: true, sortValue: (row) => row.last_used_at, cell: (row) => (row.last_used_at ? <Time value={row.last_used_at} format="relative" /> : <span className="text-muted">Never</span>) },
  { id: 'expires', header: 'Expires', nowrap: true, sortValue: (row) => row.expires_at, cell: (row) => <Expires at={row.expires_at} /> },
]

function CreateTokenDialog({ open, onOpenChange, onCreated }: { open: boolean; onOpenChange: (open: boolean) => void; onCreated: (token: CreatedApiToken) => void }) {
  const create = useCreateToken()
  const toast = useToast()
  const whenGone = useWhenGone(open)
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<Set<TokenScope>>(new Set(['read']))
  const [expiry, setExpiry] = useState<Expiry>('90')
  const [password, setPassword] = useState('')
  const [fields, setFields] = useState<Record<string, string>>({})
  const form = useRefusedFocus(fields)
  const [failure, setFailure] = useState<string | null>(null)

  const close = (next: boolean) => {
    if (!next) {
      setName('')
      setScopes(new Set(['read']))
      setExpiry('90')
      setPassword('')
      create.reset() // forgets the password and the answer
      setFields({})
      setFailure(null)
    }
    onOpenChange(next)
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setFailure(null)
    const missing: Record<string, string> = {}
    if (!name.trim()) missing.name = 'Give the token a name so you can recognize it later.'
    if (!password) missing.current_password = 'Enter your password to create a token.'
    setFields(missing)
    if (Object.keys(missing).length > 0) return
    const answer = create.mutateAsync(
      { name: name.trim(), scopes: TOKEN_SCOPES.filter((scope) => scopes.has(scope)), expires_in_days: expiry === 'never' ? null : Number(expiry), current_password: password },
      {
        onSuccess: (token) => {
          close(false)
          onCreated(token)
        },
        onError: (error) => {
          const refused = passwordProblem(error)
          if (refused) setFields({ current_password: refused })
          else if (error instanceof ApiError && error.isValidation && Object.keys(error.fieldErrors).length > 0) setFields(error.fieldErrors)
          else setFailure(errorMessage(error, 'Could not create the token.', MAYBE_CREATED))
        },
      },
    )
    announce(answer, {
      onSuccess: whenGone(({ name }) => toast.toast({ tone: 'warning', title: `The token “${name}” was created`, description: 'You had closed the dialog, so the token was not shown. Revoke it: nobody can use it.' })),
      onError: whenGone((error) => toast.error('Could not create the token', error, MAYBE_CREATED)),
    })
  }

  return (
    <Dialog
      open={open}
      onOpenChange={close}
      title="Create an API token"
      description="A token lets a script use the HTTP API as you. It can never change your password, sessions, tokens or model keys."
      footer={
        <>
          <Button onClick={() => close(false)}>Cancel</Button>
          <Button type="submit" form="create-token-form" variant="primary" loading={create.isPending}>
            Create token
          </Button>
        </>
      }
    >
      <form ref={form} id="create-token-form" onSubmit={submit} noValidate className="flex flex-col gap-4">
        {failure ? (
          <div ref={revealInDialog}>
            <Callout tone="danger">{failure}</Callout>
          </div>
        ) : null}
        <Field label="Name" error={fields.name} required hint="For example the script or machine that will use it.">
          <Input name="name" maxLength={64} autoComplete="off" autoFocus value={name} onChange={(event) => setName(event.target.value)} />
        </Field>
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-xs font-medium text-fg">Scopes</legend>
          <p className="text-xs text-muted">
            Bots, and agents that execute their orders on their own, need Trade in addition to Quant or AI.
          </p>
          {TOKEN_SCOPES.map((scope) => (
            <Checkbox
              key={scope}
              label={SCOPE_HELP[scope].label}
              description={SCOPE_HELP[scope].description}
              checked={scopes.has(scope)}
              disabled={scope === 'read'}
              onCheckedChange={(checked) =>
                setScopes((current) => {
                  const next = new Set(current)
                  if (checked) next.add(scope)
                  else next.delete(scope)
                  next.add('read')
                  return next
                })
              }
            />
          ))}
          {fields.scopes ? <p className="text-xs text-danger">{fields.scopes}</p> : null}
        </fieldset>
        <Field label="Expires after" error={fields.expires_in_days} className="max-w-48">
          <Select<Expiry> value={expiry} onValueChange={setExpiry} options={EXPIRY_OPTIONS} />
        </Field>
        <PasswordAgainField reason="A token works without your password, also after you have signed out." value={password} onChange={setPassword} error={fields.current_password} />
      </form>
    </Dialog>
  )
}

function SecretDialog({ token, onClose }: { token: CreatedApiToken | null; onClose: () => void }) {
  return (
    <Dialog
      open={token !== null}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      modalOnly
      title="Copy your new token"
      description={token ? `“${token.name}” was created.` : undefined}
      footer={<DoneButton onDone={onClose}>I have copied it</DoneButton>}
    >
      {token ? (
        <div className="flex flex-col gap-3">
          <Callout tone="warning" title="This is the only time the token is shown">
            Store it somewhere safe now. If you lose it, revoke it and create a new one.
          </Callout>
          <CodeBlock code={token.token} title="Token" wrap />
          <p className="text-xs text-muted">
            Send it as <code className="font-mono">Authorization: Bearer {token.prefix}…</code> with requests to <code className="font-mono">/api/v1</code>.
          </p>
        </div>
      ) : null}
    </Dialog>
  )
}

export function TokensSection() {
  const tokens = useTokens()
  const revoke = useRevokeToken()
  const confirm = useConfirm()
  const toast = useToast()
  const [creating, setCreating] = useState(false)
  const [created, setCreated] = useState<CreatedApiToken | null>(null)
  const list = useKeptFocus<HTMLDivElement>()

  const onRevoke = async (token: ApiToken) => {
    const ok = await confirm({
      title: `Revoke “${token.name}”?`,
      description: 'Scripts that use this token stop working immediately. This cannot be undone.',
      confirmLabel: 'Revoke token',
      tone: 'danger',
    })
    if (!ok) return
    announce(revoke.mutateAsync(token.id), {
      onSuccess: () => toast.success('Token revoked'),
      onError: (error) => toast.error('Could not revoke the token', error),
    })
  }

  return (
    <div ref={list}>
      <Card
        title="API tokens"
        description="Personal tokens for your own scripts. Everything the web client does is available through the same HTTP API."
        actions={
          <Button variant="primary" leftIcon={<PlusIcon size={14} />} onClick={() => setCreating(true)}>
            Create token
          </Button>
        }
        flush
      >
        <DataTable
          caption="API tokens"
          columns={COLUMNS}
          rows={tokens.data}
          rowKey={(row) => row.id}
          loading={tokens.isPending}
          refreshing={tokens.isFetching && !tokens.isPending}
          error={tokens.error}
          onRetry={() => void tokens.refetch()}
          rowLabel={(row) => row.name}
          rowActions={(row) => [{ label: 'Revoke token', icon: <TrashIcon size={14} />, tone: 'danger', onSelect: () => void onRevoke(row) }]}
          skeletonRows={2}
          empty={
            <EmptyState
              compact
              icon={<KeyIcon size={24} />}
              title="No API tokens yet"
              description="Create a token to place simulated orders or run backtests from your own code."
              action={<Button onClick={() => setCreating(true)}>Create token</Button>}
            />
          }
        />
      </Card>
      <CreateTokenDialog open={creating} onOpenChange={setCreating} onCreated={setCreated} />
      <SecretDialog token={created} onClose={() => setCreated(null)} />
    </div>
  )
}
