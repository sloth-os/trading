/** Paper accounts: create, trading rules, deposit or withdraw, reset, close. */
import { useState, type FormEvent, type ReactNode } from 'react'

import { useSelection } from '@/app/selection'
import { errorMessage, isApiError } from '@/lib/api'
import { formatMoney } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Card, Change, Checkbox, ConfirmDialog, DataTable, Dialog, EmptyState, Field, Input, NumberInput, PlusIcon, SegmentedControl, Select, Switch, useToast, type Column } from '@/ui'

import type { Account, World } from '../trade/types'
import { useAccountMutations, useAccounts, useWorlds } from './api'
import { useSelect } from './useSelect'
import { DEFAULT_RULES, rulesFromSettings, rulesToSettings, type CommissionKind, type RulesState } from './rules'

function Failure({ error, title }: { error: unknown; title: string }) {
  if (!error) return null
  const fields = isApiError(error) ? Object.entries(error.fieldErrors) : []
  return (
    <Callout tone="danger" title={title}>
      {fields.length > 0 ? (
        <ul className="list-disc pl-4">
          {fields.map(([field, message]) => (
            <li key={field}>{message}</li>
          ))}
        </ul>
      ) : (
        errorMessage(error)
      )}
      {isApiError(error) ? (
        <span className="mt-1 block text-xs text-muted">
          Code: <code>{error.code}</code>
        </span>
      ) : null}
    </Callout>
  )
}

const COMMISSION_OPTIONS: { value: CommissionKind; label: string }[] = [
  { value: 'none', label: 'No commission' },
  { value: 'per_share', label: 'Per share' },
  { value: 'percent', label: 'Percent of the order value' },
  { value: 'flat', label: 'Flat fee per order' },
]

function RulesFields({ rules, kind, currency, onChange }: { rules: RulesState; kind: 'cash' | 'margin'; currency: string; onChange: (patch: Partial<RulesState>) => void }) {
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border border-line p-3">
      <legend className="px-1 text-xs font-medium text-muted">Trading rules</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Commission">
          <Select value={rules.commissionKind} onValueChange={(commissionKind) => onChange({ commissionKind })} options={COMMISSION_OPTIONS} />
        </Field>
        {rules.commissionKind !== 'none' ? (
          <>
            <Field label={rules.commissionKind === 'percent' ? 'Commission rate' : rules.commissionKind === 'per_share' ? 'Commission per share' : 'Fee per order'} hint={rules.commissionKind === 'percent' ? 'At most 5%.' : undefined}>
              <NumberInput value={rules.commissionRate} onValueChange={(commissionRate) => onChange({ commissionRate })} maxDecimals={4} min="0" numeric suffix={rules.commissionKind === 'percent' ? '%' : currency} />
            </Field>
            <Field label="Minimum commission per order">
              <NumberInput value={rules.commissionMinimum} onValueChange={(commissionMinimum) => onChange({ commissionMinimum })} maxDecimals={2} min="0" numeric suffix={currency} />
            </Field>
          </>
        ) : null}
        <Field label="Slippage" hint="Basis points against you on every fill (1 bp = 0.01%).">
          <NumberInput value={rules.slippageBps} onValueChange={(slippageBps) => onChange({ slippageBps })} maxDecimals={2} min="0" max="500" numeric suffix="bps" />
        </Field>
        <Field label="Spread" hint="Simulated bid-ask spread in basis points.">
          <NumberInput value={rules.spreadBps} onValueChange={(spreadBps) => onChange({ spreadBps })} maxDecimals={2} min="0" max="500" numeric suffix="bps" />
        </Field>
        <Field label="Limit orders fill when the price">
          <Select
            value={rules.limitFill}
            onValueChange={(limitFill) => onChange({ limitFill })}
            options={[
              { value: 'touch', label: 'Touches the limit' },
              { value: 'through', label: 'Trades through the limit' },
            ]}
          />
        </Field>
      </div>
      <Checkbox checked={rules.allowFractional} onCheckedChange={(allowFractional) => onChange({ allowFractional })} label="Allow fractional quantities" />
      <Checkbox checked={rules.liquidityGuard} onCheckedChange={(liquidityGuard) => onChange({ liquidityGuard })} label="Liquidity guard" description="Reject orders above 10% of the average daily volume or in instruments below 1.00." />
      {kind === 'margin' ? (
        <>
          <Checkbox checked={rules.allowShort} onCheckedChange={(allowShort) => onChange({ allowShort })} label="Allow short selling" description="Selling more than you hold opens a short position and pays a borrow fee." />
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Initial margin" hint="50% means up to 2× leverage.">
              <NumberInput value={rules.initialMargin} onValueChange={(initialMargin) => onChange({ initialMargin })} maxDecimals={2} min="10" max="100" numeric suffix="%" />
            </Field>
            <Field label="Maintenance margin, long">
              <NumberInput value={rules.maintenanceLong} onValueChange={(maintenanceLong) => onChange({ maintenanceLong })} maxDecimals={2} min="5" max="100" numeric suffix="%" />
            </Field>
            <Field label="Maintenance margin, short">
              <NumberInput value={rules.maintenanceShort} onValueChange={(maintenanceShort) => onChange({ maintenanceShort })} maxDecimals={2} min="5" max="100" numeric suffix="%" />
            </Field>
            <Field label="Margin interest per year">
              <NumberInput value={rules.marginRate} onValueChange={(marginRate) => onChange({ marginRate })} maxDecimals={2} min="0" max="100" numeric suffix="%" />
            </Field>
            <Field label="Borrow fee per year">
              <NumberInput value={rules.borrowRate} onValueChange={(borrowRate) => onChange({ borrowRate })} maxDecimals={2} min="0" max="100" numeric suffix="%" />
            </Field>
          </div>
        </>
      ) : null}
    </fieldset>
  )
}

function FormDialog({ title, description, formId, submitLabel, pending, disabled, onClose, onSubmit, size, tone, children }: { title: string; description?: ReactNode; formId: string; submitLabel: string; pending: boolean; disabled?: boolean; onClose: () => void; onSubmit: () => void; size?: 'sm' | 'md' | 'lg'; tone?: 'danger'; children: ReactNode }) {
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!disabled) onSubmit()
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={title}
      description={description}
      size={size}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant={tone === 'danger' ? 'danger' : 'primary'} type="submit" form={formId} loading={pending} disabled={disabled}>
            {submitLabel}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="flex flex-col gap-3" noValidate>
        {children}
      </form>
    </Dialog>
  )
}

function CreateAccountDialog({ worlds, defaultWorldId, onClose, onCreated }: { worlds: readonly World[]; defaultWorldId: number | null; onClose: () => void; onCreated: (account: Account) => void }) {
  const { create } = useAccountMutations()
  const [name, setName] = useState('')
  const [worldId, setWorldId] = useState(String(defaultWorldId ?? worlds[0]?.id ?? 1))
  const [kind, setKind] = useState<'cash' | 'margin'>('cash')
  const [startingCash, setStartingCash] = useState('')
  const [isPublic, setIsPublic] = useState(false)
  const [rules, setRules] = useState<RulesState>(DEFAULT_RULES)
  const [showRules, setShowRules] = useState(false)
  const toast = useToast()
  const whenGone = useWhenGone()
  const world = worlds.find((item) => String(item.id) === worldId)
  const live = world?.kind === 'live'

  const submit = () =>
    announce(create.mutateAsync(
      {
        name: name.trim(),
        world_id: Number(worldId),
        kind,
        starting_cash: startingCash.trim() || null,
        is_public: live && isPublic,
        settings: showRules ? rulesToSettings(rules, kind) : null,
      },
      { onSuccess: onCreated },
    ), {
      onSuccess: (account) => toast.success('Account created', `${account.name} is ready with ${formatMoney(account.cash, { currency: account.currency })}.`),
      onError: whenGone((error) => toast.error('Could not create the account', error)),
    })

  return (
    <FormDialog title="New paper account" description="An account holds simulated cash in one world. Nothing here involves real money." formId="create-account" submitLabel="Create account" pending={create.isPending} disabled={!name.trim()} onClose={onClose} onSubmit={submit} size="lg">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name" required>
          <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} autoFocus placeholder="Practice account" />
        </Field>
        <Field label="World" hint={live ? 'Follows the real clock.' : 'A replay world: time moves when you step it.'}>
          <Select value={worldId} onValueChange={setWorldId} options={worlds.map((item) => ({ value: String(item.id), label: `${item.name} (${item.kind === 'live' ? 'live' : 'replay'})` }))} />
        </Field>
        <Field label="Account type">
          <SegmentedControl
            value={kind}
            onValueChange={setKind}
            options={[
              { value: 'cash', label: 'Cash' },
              { value: 'margin', label: 'Margin' },
            ]}
          />
        </Field>
        <Field label="Starting cash" labelAside="optional" hint="Leave empty for the installation's default.">
          <NumberInput value={startingCash} onValueChange={setStartingCash} maxDecimals={2} min="0" numeric placeholder="100000.00" />
        </Field>
      </div>
      <p className="text-xs text-muted">
        {kind === 'cash'
          ? 'Cash account: you can only spend the cash you have; no short selling.'
          : 'Margin account: buying power up to the initial margin rate, optional short selling, margin calls and forced liquidation. No settlement delay and no intraday margin rule are simulated.'}
      </p>
      {live ? <Checkbox checked={isPublic} onCheckedChange={setIsPublic} label="Show on the public leaderboard" description="Your display name, the account name and its returns become visible to other users. The liquidity guard always applies." /> : null}
      <Switch checked={showRules} onCheckedChange={setShowRules} label="Customize trading rules" description="Commission, slippage, margin and shorting. The defaults are used otherwise." />
      {showRules ? <RulesFields rules={rules} kind={kind} currency="USD" onChange={(patch) => setRules((current) => ({ ...current, ...patch }))} /> : null}
      <Failure error={create.error} title="The account was not created" />
    </FormDialog>
  )
}

function SettingsDialog({ account, live, onClose }: { account: Account; live: boolean; onClose: () => void }) {
  const { update } = useAccountMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [name, setName] = useState(account.name)
  const [isPublic, setIsPublic] = useState(account.is_public)
  const [rules, setRules] = useState<RulesState>(() => rulesFromSettings(account.settings))
  const fixed = account.competition_id !== null
  const submit = () =>
    announce(update.mutateAsync(
      { accountId: account.id, body: { name: name.trim(), ...(fixed ? {} : { settings: rulesToSettings(rules, account.kind), is_public: live ? isPublic : undefined }) } },
      { onSuccess: onClose },
    ), { onSuccess: () => toast.success('Account settings saved'), onError: whenGone((error) => toast.error('Could not save the account settings', error)) })
  return (
    <FormDialog title={`Settings of ${account.name}`} description="New rules apply to orders submitted from now on." formId="account-settings" submitLabel="Save settings" pending={update.isPending} disabled={!name.trim()} onClose={onClose} onSubmit={submit} size="lg">
      <Field label="Name" required>
        <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} />
      </Field>
      {fixed ? (
        <Callout tone="info">The rules of a competition account are fixed.</Callout>
      ) : (
        <>
          {live ? <Checkbox checked={isPublic} onCheckedChange={setIsPublic} label="Show on the public leaderboard" description="Your display name, the account name and its returns become visible to other users." /> : null}
          <RulesFields rules={rules} kind={account.kind} currency={account.currency} onChange={(patch) => setRules((current) => ({ ...current, ...patch }))} />
        </>
      )}
      <Failure error={update.error} title="The settings were not saved" />
    </FormDialog>
  )
}

function CashDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const { cash } = useAccountMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [action, setAction] = useState<'deposit' | 'withdraw'>('deposit')
  const [amount, setAmount] = useState('')
  const [memo, setMemo] = useState('')
  const submit = () =>
    announce(cash.mutateAsync({ accountId: account.id, action, amount, memo: memo.trim() }, { onSuccess: onClose }), {
      onSuccess: (updated) => toast.success(action === 'deposit' ? 'Cash deposited' : 'Cash withdrawn', `Cash is now ${formatMoney(updated.cash, { currency: updated.currency })}.`),
      onError: whenGone((error) => toast.error(action === 'deposit' ? 'Could not deposit the cash' : 'Could not withdraw the cash', error)),
    })
  return (
    <FormDialog
      title={`Deposit or withdraw: ${account.name}`}
      description={`Virtual cash. Current cash: ${formatMoney(account.cash, { currency: account.currency })}. Returns are measured net of these flows.`}
      formId="account-cash"
      submitLabel={action === 'deposit' ? 'Deposit' : 'Withdraw'}
      pending={cash.isPending}
      disabled={!amount.trim() || Number(amount) <= 0}
      onClose={onClose}
      onSubmit={submit}
    >
      <Field label="Action">
        <SegmentedControl
          value={action}
          onValueChange={setAction}
          options={[
            { value: 'deposit', label: 'Deposit' },
            { value: 'withdraw', label: 'Withdraw' },
          ]}
        />
      </Field>
      <Field label="Amount" required>
        <NumberInput value={amount} onValueChange={setAmount} maxDecimals={2} min="0" numeric suffix={account.currency} autoFocus />
      </Field>
      <Field label="Memo" labelAside="optional">
        <Input value={memo} onChange={(event) => setMemo(event.target.value)} maxLength={200} />
      </Field>
      <Failure error={cash.error} title="The cash was not moved" />
    </FormDialog>
  )
}

function ResetDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const { reset } = useAccountMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [startingCash, setStartingCash] = useState('')
  const submit = () =>
    announce(reset.mutateAsync({ accountId: account.id, startingCash: startingCash.trim() || null }, { onSuccess: onClose }), {
      onSuccess: () => toast.success('Account reset', `${account.name} starts over.`),
      onError: whenGone((error) => toast.error('Could not reset the account', error)),
    })
  return (
    <FormDialog title={`Reset ${account.name}?`} description="All positions are removed, working orders are canceled and cash returns to the starting amount. The history stays, and the reset is counted and shown on leaderboards. This cannot be undone." formId="account-reset" submitLabel="Reset account" pending={reset.isPending} onClose={onClose} onSubmit={submit} tone="danger">
      <Field label="Starting cash" labelAside="optional" hint={`Leave empty to start again with ${formatMoney(account.starting_cash, { currency: account.currency })}.`}>
        <NumberInput value={startingCash} onValueChange={setStartingCash} maxDecimals={2} min="0" numeric suffix={account.currency} />
      </Field>
      <Failure error={reset.error} title="The account was not reset" />
    </FormDialog>
  )
}

type DialogState = { kind: 'create' } | { kind: 'settings' | 'cash' | 'reset' | 'close'; account: Account } | null

export function AccountsPage() {
  const selection = useSelection()
  const [includeClosed, setIncludeClosed] = useState(false)
  const accounts = useAccounts(includeClosed)
  const worlds = useWorlds()
  const { close } = useAccountMutations()
  const toast = useToast()
  const [dialog, setDialog] = useState<DialogState>(null)
  const selectAccount = useSelect()
  const worldById = new Map((worlds.data ?? []).map((world) => [world.id, world]))

  const select = (account: Account) => selectAccount(account.world_id, account.id)

  const columns: Column<Account>[] = [
    {
      id: 'name',
      header: 'Account',
      sortValue: (row) => row.name,
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium">{row.name}</span>
          {row.id === selection.accountId ? <Badge tone="accent">Selected</Badge> : null}
          {row.status === 'closed' ? <Badge>Closed</Badge> : null}
          {row.margin_call ? <Badge tone="danger">Margin call</Badge> : null}
          {row.is_public ? <Badge tone="info">Public</Badge> : null}
          {row.automation ? <Badge tone="info">Automated</Badge> : null}
        </span>
      ),
    },
    { id: 'world', header: 'World', hideBelow: 'md', cell: (row) => worldById.get(row.world_id)?.name ?? (row.world_kind === 'live' ? 'Live market' : `Replay world ${row.world_id}`) },
    { id: 'kind', header: 'Type', hideBelow: 'lg', cell: (row) => (row.kind === 'margin' ? 'Margin' : 'Cash') },
    { id: 'equity', header: 'Equity', align: 'right', sortValue: (row) => Number(row.equity), cell: (row) => formatMoney(row.equity, { currency: row.currency }) },
    { id: 'cash', header: 'Cash', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.cash, { currency: row.currency }) },
    { id: 'pnl', header: 'Net P&L', headerLabel: 'Net profit and loss', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.net_pnl} kind="money" currency={row.currency} /> },
    { id: 'return', header: 'Return', align: 'right', sortValue: (row) => row.total_return, cell: (row) => <Change value={row.total_return} kind="percent" /> },
    { id: 'resets', header: 'Resets', align: 'right', hideBelow: 'xl', cell: (row) => row.reset_count },
  ]

  return (
    <div className="flex flex-col gap-4">
      <Card
        flush
        title="Paper accounts"
        description="Each account trades simulated cash in one world, under its own rules."
        actions={
          <>
            <Checkbox checked={includeClosed} onCheckedChange={setIncludeClosed} label="Show closed" />
            <Button variant="primary" size="sm" leftIcon={<PlusIcon size={14} />} onClick={() => setDialog({ kind: 'create' })}>
              New account
            </Button>
          </>
        }
      >
        <DataTable
          caption="Paper accounts"
          columns={columns}
          rows={accounts.data}
          rowKey={(row) => row.id}
          loading={accounts.isPending}
          refreshing={accounts.isFetching && !accounts.isPending}
          error={accounts.error ?? undefined}
          onRetry={() => void accounts.refetch()}
          rowLabel={(row) => row.name}
          rowActions={(row) =>
            row.status === 'closed'
              ? []
              : [
                  { label: 'Use this account', onSelect: () => select(row), disabled: row.id === selection.accountId },
                  { label: 'Settings and rules', onSelect: () => setDialog({ kind: 'settings', account: row }) },
                  { label: 'Deposit or withdraw', onSelect: () => setDialog({ kind: 'cash', account: row }), disabled: row.competition_id !== null },
                  { label: 'Reset', tone: 'danger', onSelect: () => setDialog({ kind: 'reset', account: row }), disabled: row.competition_id !== null },
                  { label: 'Close account', tone: 'danger', onSelect: () => setDialog({ kind: 'close', account: row }) },
                ]
          }
          empty={
            <EmptyState
              title="No paper account yet"
              description="Create an account to start trading with simulated money."
              action={
                <Button variant="primary" onClick={() => setDialog({ kind: 'create' })}>
                  Create an account
                </Button>
              }
            />
          }
        />
      </Card>

      {dialog?.kind === 'create' ? (
        <CreateAccountDialog
          worlds={worlds.data ?? []}
          defaultWorldId={selection.worldId}
          onClose={() => setDialog(null)}
          onCreated={(account) => {
            setDialog(null)
            select(account)
          }}
        />
      ) : null}
      {dialog?.kind === 'settings' ? <SettingsDialog account={dialog.account} live={dialog.account.world_kind === 'live'} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'cash' ? <CashDialog account={dialog.account} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'reset' ? <ResetDialog account={dialog.account} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'close' ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setDialog(null)}
          title={`Close ${dialog.account.name}?`}
          description="Working orders are canceled and the account can no longer trade. Its history is kept. This cannot be undone."
          confirmLabel="Close account"
          tone="danger"
          onConfirm={async () => {
            await close.mutateAsync(dialog.account.id)
            toast.success('Account closed', dialog.account.name)
            setDialog(null)
          }}
        />
      ) : null}
    </div>
  )
}
