/** Paper accounts: create, trading rules, deposit or withdraw, reset, close. */
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useSelection } from '@/app/selection'
import { formatMoney } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Card, Change, Checkbox, ConfirmDialog, DataTable, EmptyState, Field, Input, NumberInput, PlusIcon, SegmentedControl, Select, Switch, useToast, type Column } from '@/ui'

import type { Account, AccountUpdate, World } from '../trade/types'
import { useAccountMutations, useAccountValues, useWorlds } from './api'
import { Failure, FormDialog, noticeFailure, RulesFields, StartingCashField, startingCashError } from './forms'
import { changedSettings, DEFAULT_RULES, rulesErrors, rulesFromSettings, rulesToSettings, type RulesState } from './rules'
import { useSelect } from './useSelect'

/** The leaderboard begins with this equity (`MIN_EQUITY` of the simulator). */
const PUBLIC_MIN_CASH = 1000
const PUBLIC_RULES = 'Your display name, the account name, its returns and the number of your attempts become visible to other users. The account needs at least $1,000, the liquidity guard always applies, and no money can be paid in or out while it is public.'
/** What is said when an account with a past is made public. */
const RECORD_BEGINS = `${PUBLIC_RULES} The record begins with the next close: what the account did before does not count.`
const RECORD_ENDS = `${PUBLIC_RULES} If you take it off the leaderboard, its record starts over when you put it back.`
const MAYBE_CREATED = 'The account may have been created. Look at the list of accounts before you try again.'
const MAYBE_RESET = 'The account may have been reset. Look at the list of accounts before you try again.'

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
  const errors = showRules ? rulesErrors(rules, kind) : {}
  const lowestCash = live && isPublic ? PUBLIC_MIN_CASH : undefined
  const valid = name.trim() !== '' && !startingCashError(startingCash, lowestCash) && Object.keys(errors).length === 0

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
      onError: whenGone(noticeFailure(toast, 'Could not create the account', MAYBE_CREATED)),
    })

  return (
    <FormDialog title="New paper account" description="An account holds simulated cash in one world. Nothing here involves real money." formId="create-account" submitLabel="Create account" pending={create.isPending} disabled={!valid} onClose={onClose} onSubmit={submit} size="lg">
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
        <StartingCashField value={startingCash} lowest={lowestCash} onValueChange={setStartingCash} />
      </div>
      <p className="text-xs text-muted">
        {kind === 'cash'
          ? 'Cash account: you can only spend the cash you have; no short selling.'
          : 'Margin account: buying power up to the initial margin rate, optional short selling, margin calls and forced liquidation. No settlement delay and no intraday margin rule are simulated.'}
      </p>
      {live ? <Checkbox checked={isPublic} onCheckedChange={setIsPublic} label="Show on the public leaderboard" description={PUBLIC_RULES} /> : null}
      <Switch checked={showRules} onCheckedChange={setShowRules} label="Customize trading rules" description="Commission, slippage, margin and shorting. The defaults are used otherwise." />
      {showRules ? <RulesFields rules={rules} errors={errors} kind={kind} currency="USD" guardAlwaysOn={live && isPublic} onChange={(patch) => setRules((current) => ({ ...current, ...patch }))} /> : null}
      <Failure error={create.error} title="The account was not created" unsure={MAYBE_CREATED} />
    </FormDialog>
  )
}

function SettingsDialog({ account, live, onClose }: { account: Account; live: boolean; onClose: () => void }) {
  const { update } = useAccountMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [name, setName] = useState(account.name)
  const [isPublic, setIsPublic] = useState(account.is_public)
  const [saved] = useState<RulesState>(() => rulesFromSettings(account.settings))
  const [rules, setRules] = useState(saved)
  const fixed = account.competition_id !== null
  const errors = rulesErrors(rules, account.kind)
  const submit = () => {
    const settings = changedSettings(saved, rules, account.kind)
    const body: AccountUpdate = { name: name.trim() }
    if (Object.keys(settings).length > 0) body.settings = settings
    if (isPublic !== account.is_public) body.is_public = isPublic
    announce(update.mutateAsync({ accountId: account.id, body }, { onSuccess: onClose }), { onSuccess: () => toast.success('Account settings saved'), onError: whenGone((error) => toast.error('Could not save the account settings', error)) })
  }
  return (
    <FormDialog title={`Settings of ${account.name}`} description="New rules apply to orders submitted from now on." formId="account-settings" submitLabel="Save settings" pending={update.isPending} disabled={!name.trim() || Object.keys(errors).length > 0} onClose={onClose} onSubmit={submit} size="lg">
      <Field label="Name" required>
        <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} />
      </Field>
      {fixed ? (
        <Callout tone="info">The rules of a competition account are the same for everybody and cannot be changed. To give it up, leave the competition.</Callout>
      ) : (
        <>
          {live ? <Checkbox checked={isPublic} onCheckedChange={setIsPublic} label="Show on the public leaderboard" description={account.is_public ? RECORD_ENDS : RECORD_BEGINS} /> : null}
          <RulesFields rules={rules} errors={errors} kind={account.kind} currency={account.currency} guardAlwaysOn={isPublic} onChange={(patch) => setRules((current) => ({ ...current, ...patch }))} />
        </>
      )}
      <Failure error={update.error} title="The settings were not saved" />
    </FormDialog>
  )
}

/** `readAt`: when the balance of `account` was read, 0 if the last attempt failed. */
function CashDialog({ account, readAt, onClose }: { account: Account; readAt: number; onClose: () => void }) {
  const { cash } = useAccountMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [action, setAction] = useState<'deposit' | 'withdraw'>('deposit')
  const [amount, setAmount] = useState('')
  const [memo, setMemo] = useState('')
  const [before, setBefore] = useState(account.cash)
  const barred = account.is_public
  const money = (value: string) => formatMoney(value, { currency: account.currency })
  const unsure = readAt >= cash.submittedAt
    ? `The cash may have been moved: it was ${money(before)} before and is ${money(account.cash)} now. Check this before you try again.`
    : 'The cash may have been moved, and the balance cannot be read at the moment. Check it before you try again.'
  const submit = () => {
    setBefore(account.cash)
    announce(cash.mutateAsync({ accountId: account.id, action, amount, memo: memo.trim() }, { onSuccess: onClose }), {
      onSuccess: (updated) => toast.success(action === 'deposit' ? 'Cash deposited' : 'Cash withdrawn', `Cash is now ${formatMoney(updated.cash, { currency: updated.currency })}.`),
      onError: whenGone(noticeFailure(toast, action === 'deposit' ? 'Could not deposit the cash' : 'Could not withdraw the cash', `The cash of ${account.name} may have been moved. Check the balance before you try again.`)),
    })
  }
  return (
    <FormDialog
      title={`Deposit or withdraw: ${account.name}`}
      description={`Virtual cash. Current cash: ${money(account.cash)}. Returns are measured net of these flows.`}
      formId="account-cash"
      submitLabel={action === 'deposit' ? 'Deposit' : 'Withdraw'}
      pending={cash.isPending}
      disabled={barred || !amount.trim() || Number(amount) <= 0}
      onClose={onClose}
      onSubmit={submit}
    >
      {barred ? (
        <Callout tone="info" title="No payments on the public leaderboard">
          Take the account off the leaderboard in its settings first. Its record starts over when you put it back.
        </Callout>
      ) : (
        <>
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
        </>
      )}
      <Failure error={cash.error} title="The cash was not moved" unsure={unsure} />
    </FormDialog>
  )
}

function ResetDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const { reset } = useAccountMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [startingCash, setStartingCash] = useState('')
  const cashError = startingCashError(startingCash, account.is_public ? PUBLIC_MIN_CASH : undefined)
  const submit = () =>
    announce(reset.mutateAsync({ accountId: account.id, startingCash: startingCash.trim() || null }, { onSuccess: onClose }), {
      onSuccess: () => toast.success('Account reset', `${account.name} starts over.`),
      onError: whenGone(noticeFailure(toast, 'Could not reset the account', MAYBE_RESET)),
    })
  return (
    <FormDialog
      title={`Reset ${account.name}?`}
      description={`The account starts again with its starting cash. Its positions, orders, executions, cash movements and performance history are deleted.${account.is_public ? ' On the leaderboard a new record begins, which counts as another attempt.' : ''} This cannot be undone. To keep the history, close the account and open a new one.`}
      formId="account-reset"
      submitLabel="Reset account"
      pending={reset.isPending}
      disabled={cashError !== undefined}
      onClose={onClose}
      onSubmit={submit}
      tone="danger"
    >
      <Field label="Starting cash" labelAside="optional" error={cashError} hint={`Leave empty to start again with ${formatMoney(account.starting_cash, { currency: account.currency })}.`}>
        <NumberInput value={startingCash} onValueChange={setStartingCash} maxDecimals={2} min="0" numeric suffix={account.currency} />
      </Field>
      <Failure error={reset.error} title="The account was not reset" unsure={MAYBE_RESET} />
    </FormDialog>
  )
}

type DialogState = { kind: 'create' } | { kind: 'settings' | 'cash' | 'reset' | 'close'; account: Account } | null

export function AccountsPage() {
  const selection = useSelection()
  const [includeClosed, setIncludeClosed] = useState(false)
  const accounts = useAccountValues(includeClosed)
  const worlds = useWorlds()
  const { close } = useAccountMutations()
  const toast = useToast()
  const [dialog, setDialog] = useState<DialogState>(null)
  const selectAccount = useSelect()
  const navigate = useNavigate()
  const worldById = new Map((worlds.data ?? []).map((world) => [world.id, world]))

  const select = (account: Account) => selectAccount(account.world_id, account.id)

  const columns: Column<Account>[] = [
    {
      id: 'name',
      header: 'Account',
      sortValue: (row) => row.name,
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <Link to={`/simulator/accounts/${row.id}`} className="rounded-sm font-medium text-accent-text hover:underline">
            {row.name}
          </Link>
          {row.id === selection.accountId ? <Badge tone="accent">Selected</Badge> : null}
          {row.status === 'closed' ? <Badge>Closed</Badge> : null}
          {row.standstill && row.status === 'active' ? (
            <Badge tone="warning" title={row.standstill.message}>
              Stands still
            </Badge>
          ) : null}
          {row.margin_call ? <Badge tone="danger">Margin call</Badge> : null}
          {row.is_public ? <Badge tone="info">Public</Badge> : null}
          {row.automation ? <Badge tone="info">Automated</Badge> : null}
          {row.competition_id !== null ? (
            <Link to={`/simulator/competitions/${row.competition_id}`} className="rounded-sm text-xs font-medium text-accent-text underline">
              Competition
            </Link>
          ) : null}
        </span>
      ),
    },
    { id: 'world', header: 'World', hideBelow: 'md', cell: (row) => worldById.get(row.world_id)?.name ?? (row.world_kind === 'live' ? 'Live market' : `Replay world ${row.world_id}`) },
    { id: 'kind', header: 'Type', hideBelow: 'lg', cell: (row) => (row.kind === 'margin' ? 'Margin' : 'Cash') },
    { id: 'equity', header: 'Equity', align: 'right', sortValue: (row) => Number(row.equity), cell: (row) => formatMoney(row.equity, { currency: row.currency }), narrow: (row) => <Change value={row.total_return} kind="percent" /> },
    { id: 'cash', header: 'Cash', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.cash, { currency: row.currency }) },
    { id: 'pnl', header: 'Net P&L', headerLabel: 'Net profit and loss', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.net_pnl} kind="money" currency={row.currency} /> },
    { id: 'return', header: 'Return', align: 'right', hideBelow: 'md', sortValue: (row) => row.total_return, cell: (row) => <Change value={row.total_return} kind="percent" /> },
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
          phoneBelow={42}
          columns={columns}
          rows={accounts.data}
          rowKey={(row) => row.id}
          loading={accounts.isPending}
          refreshing={accounts.isFetching && !accounts.isPending}
          error={accounts.error ?? undefined}
          onRetry={() => void accounts.refetch()}
          rowLabel={(row) => row.name}
          rowActions={(row) => {
            const history = { label: 'Orders and performance', onSelect: () => void navigate(`/simulator/accounts/${row.id}`) }
            if (row.status === 'closed') return [history]
            return [
              { label: 'Use this account', onSelect: () => select(row), disabled: row.id === selection.accountId },
              history,
              { label: 'Settings and rules', onSelect: () => setDialog({ kind: 'settings', account: row }), disabled: row.standstill !== null },
              { label: 'Deposit or withdraw', onSelect: () => setDialog({ kind: 'cash', account: row }), disabled: row.competition_id !== null || row.standstill !== null },
              { label: 'Reset', tone: 'danger', onSelect: () => setDialog({ kind: 'reset', account: row }), disabled: row.competition_id !== null },
              { label: 'Close account', tone: 'danger', onSelect: () => setDialog({ kind: 'close', account: row }), disabled: row.competition_id !== null },
            ]
          }}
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
          // The accounts of a competition are opened by joining it.
          worlds={(worlds.data ?? []).filter((world) => world.competition_id === null)}
          defaultWorldId={selection.world?.competition_id == null ? selection.worldId : null}
          onClose={() => setDialog(null)}
          onCreated={(account) => {
            setDialog(null)
            select(account)
          }}
        />
      ) : null}
      {dialog?.kind === 'settings' ? <SettingsDialog account={dialog.account} live={dialog.account.world_kind === 'live'} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'cash' ? <CashDialog account={accounts.data?.find((row) => row.id === dialog.account.id) ?? dialog.account} readAt={accounts.isError ? 0 : accounts.dataUpdatedAt} onClose={() => setDialog(null)} /> : null}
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
