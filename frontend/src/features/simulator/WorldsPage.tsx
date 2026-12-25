/** Worlds: the live market and the user's replay worlds, with the clock controls of the selected one. */
import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'

import { useMeta } from '@/app/meta'
import { useSelection } from '@/app/selection'
import { errorMessage } from '@/lib/api'
import { counted, formatDate, formatPeriod } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Card, ConfirmDialog, DataTable, DateInput, Dialog, EmptyState, Field, Input, PlusIcon, SegmentedControl, Select, Time, useToast, type Column } from '@/ui'

import type { World, WorldCreate } from '../trade/types'
import { useAccounts, useCreateWorld, useDeleteWorld, useScenarios, useUpdateWorld, useWorlds } from './api'
import { Failure, noticeFailure } from './forms'
import { useSelect } from './useSelect'
import { SPEED_OPTIONS, WorldClockControls } from './WorldClockControls'

/** From this day on every live source of US stock history has prices; before it only Nasdaq does. */
const FULL_HISTORY_START = '2007-03-01'
const MAYBE_CREATED = 'The world may have been created. Look at the list of worlds before you try again.'

export function CreateWorldDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (world: World) => void }) {
  const meta = useMeta()
  const scenarios = useScenarios()
  const create = useCreateWorld()
  const [source, setSource] = useState<'date' | 'scenario'>('date')
  const [name, setName] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [scenario, setScenario] = useState('')
  const [chosenMode, setChosenMode] = useState<WorldCreate['data_mode'] | null>(null)
  const [calendar, setCalendar] = useState<WorldCreate['calendar']>('XNYS')
  const [speed, setSpeed] = useState('1')
  const [touched, setTouched] = useState(false)
  const toast = useToast()
  const whenGone = useWhenGone()

  // Until the user has chosen: the server may still be finding out whether it has real prices.
  const dataMode = chosenMode ?? (meta.data?.data_mode === 'synthetic' ? 'synthetic' : 'market')
  const today = new Date().toISOString().slice(0, 10)
  const chosen = scenarios.data?.find((item) => item.key === scenario)
  const startError = source === 'date' ? (!start ? 'Choose the first day of the replay.' : start >= today ? 'The start date must be in the past.' : undefined) : undefined
  const endError = source === 'date' && end && start && end <= start ? 'The end date must be after the start date.' : undefined
  const firstDay = source === 'date' ? start : (chosen?.start ?? '')
  const historyMayBeMissing = dataMode === 'market' && meta.data?.data_mode === 'live' && firstDay !== '' && firstDay < FULL_HISTORY_START
  const scenarioError = source === 'scenario' && !scenario ? 'Choose a scenario.' : undefined
  const valid = !startError && !endError && !scenarioError

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setTouched(true)
    if (!valid) return
    const body: WorldCreate = { name: name.trim(), data_mode: dataMode, calendar, speed: Number(speed) }
    if (source === 'scenario') body.scenario = scenario
    else {
      body.start = start
      if (end) body.end = end
    }
    announce(create.mutateAsync(body, { onSuccess: onCreated }), { onSuccess: (world) => toast.success('World created', `Create an account in ${world.name} to trade.`), onError: whenGone(noticeFailure(toast, 'Could not create the world', MAYBE_CREATED)) })
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="New replay world"
      description="A replay world starts in the past. Time moves only when you step or play it, and nothing after its clock is visible."
      size="lg"
      modalOnly
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="create-world" loading={create.isPending}>
            Create world
          </Button>
        </>
      }
    >
      <form id="create-world" onSubmit={submit} className="flex flex-col gap-3" noValidate>
        <Field label="Start from">
          <SegmentedControl
            value={source}
            onValueChange={setSource}
            options={[
              { value: 'date', label: 'A start date' },
              { value: 'scenario', label: 'A preset scenario' },
            ]}
          />
        </Field>
        {source === 'date' ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Start date" required error={touched ? startError : undefined}>
              <DateInput value={start} onValueChange={setStart} max={today} />
            </Field>
            <Field label="End date" labelAside="optional" error={touched ? endError : undefined} hint="Without an end the world can run up to the present.">
              <DateInput value={end} onValueChange={setEnd} min={start || undefined} max={today} />
            </Field>
          </div>
        ) : (
          <Field label="Scenario" required error={touched ? scenarioError : (scenarios.error ? errorMessage(scenarios.error) : undefined)} hint={chosen ? `${chosen.description} ${formatPeriod(chosen.start, chosen.end)}.` : undefined}>
            <Select value={scenario} onValueChange={setScenario} placeholder={scenarios.isPending ? 'Loading scenarios…' : 'Choose a scenario'} options={(scenarios.data ?? []).map((item) => ({ value: item.key, label: item.name }))} />
          </Field>
        )}
        <Field label="Name" labelAside="optional" hint="Defaults to the scenario name or the start date.">
          <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={100} placeholder="My time machine" />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Data" hint={dataMode === 'synthetic' ? 'A generated market: only the built-in SYN- instruments exist. Works offline.' : 'Real historical prices from the market data source.'}>
            <Select
              value={dataMode}
              onValueChange={setChosenMode}
              options={[
                { value: 'market', label: 'Real history' },
                { value: 'synthetic', label: 'Synthetic market' },
              ]}
            />
          </Field>
          <Field label="Calendar">
            <Select
              value={calendar}
              onValueChange={setCalendar}
              options={[
                { value: 'XNYS', label: 'New York Stock Exchange sessions' },
                { value: '24x7', label: 'Every day (crypto)' },
              ]}
            />
          </Field>
          <Field label="Play speed">
            <Select value={speed} onValueChange={setSpeed} options={SPEED_OPTIONS} />
          </Field>
        </div>
        {historyMayBeMissing ? (
          <Callout tone="warning" title="Real prices may be missing">
            Not every data source reaches back before March 2007. When none that does is answering, instruments have no price at the start of this world and cannot be traded. The synthetic market covers every start date.
          </Callout>
        ) : null}
        <Failure error={create.error} title="The world was not created" unsure={MAYBE_CREATED} />
      </form>
    </Dialog>
  )
}

function RenameDialog({ world, onClose }: { world: World; onClose: () => void }) {
  const update = useUpdateWorld()
  const [name, setName] = useState(world.name)
  const toast = useToast()
  const whenGone = useWhenGone()
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!name.trim()) return
    announce(update.mutateAsync({ worldId: world.id, body: { name: name.trim() } }, { onSuccess: onClose }), { onError: whenGone((error) => toast.error('The world was not renamed', error)) })
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Rename world"
      size="sm"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="rename-world" loading={update.isPending} disabled={!name.trim()}>
            Save name
          </Button>
        </>
      }
    >
      <form id="rename-world" onSubmit={submit} className="flex flex-col gap-3">
        <Field label="Name" required>
          <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={100} autoFocus />
        </Field>
        <Failure error={update.error} title="The world was not renamed" />
      </form>
    </Dialog>
  )
}

function DeleteWorldDialog({ world, onClose }: { world: World; onClose: () => void }) {
  const remove = useDeleteWorld()
  const toast = useToast()
  // Closed accounts are deleted too, and the page itself lists the open ones only.
  const accounts = useAccounts(true).data?.filter((account) => account.world_id === world.id)
  const closed = accounts?.filter((account) => account.status === 'closed').length ?? 0
  const lost = accounts ? `The world, its ${counted(accounts.length - closed, 'open account')} and ${counted(closed, 'closed account')}` : 'The world and all its accounts, open and closed,'
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Delete ${world.name}?`}
      description={`${lost} are removed, with their orders, history, bots and agents. This cannot be undone.`}
      confirmLabel="Delete world"
      tone="danger"
      onConfirm={async () => {
        await remove.mutateAsync(world.id)
        toast.success('World deleted', world.name)
        onClose()
      }}
    />
  )
}

type DialogState = { kind: 'create' } | { kind: 'rename' | 'delete'; world: World } | null

export function WorldsPage() {
  const selection = useSelection()
  const worlds = useWorlds()
  const accounts = useAccounts()
  const select = useSelect()
  const [dialog, setDialog] = useState<DialogState>(null)
  const accountCount = (worldId: number) => (accounts.data ?? []).filter((account) => account.world_id === worldId).length

  const columns: Column<World>[] = [
    {
      id: 'name',
      header: 'World',
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium">{row.name}</span>
          {row.id === selection.worldId ? <Badge tone="accent">Selected</Badge> : null}
          {row.competition_id !== null ? (
            <Link to={`/simulator/competitions/${row.competition_id}`} className="rounded-sm text-xs font-medium text-accent-text underline">
              Competition
            </Link>
          ) : null}
        </span>
      ),
      narrow: (row) => (row.kind === 'live' ? 'Live' : 'Replay'),
    },
    { id: 'kind', header: 'Kind', hideBelow: 'md', cell: (row) => (row.kind === 'live' ? 'Live' : 'Replay') },
    { id: 'data', header: 'Data', hideBelow: 'md', cell: (row) => (row.data_mode === 'synthetic' ? 'Synthetic market' : 'Real history') },
    { id: 'now', header: 'World time', nowrap: true, times: true, cell: (row) => <Time value={row.now_ts} world={row.kind === 'replay'} /> },
    { id: 'window', header: 'Window', hideBelow: 'lg', nowrap: true, cell: (row) => (row.kind === 'live' ? 'Follows the real clock' : `${formatDate(row.start)} to ${row.end ? formatDate(row.end) : 'the present'}`) },
    { id: 'status', header: 'Status', cell: (row) => <Badge tone={row.status === 'running' ? 'info' : row.status === 'finished' ? 'success' : 'neutral'}>{row.kind === 'live' ? 'Live' : row.status === 'running' ? 'Playing' : row.status === 'finished' ? 'Finished' : 'Paused'}</Badge> },
    { id: 'accounts', header: 'Accounts', align: 'right', hideBelow: 'md', cell: (row) => accountCount(row.id) },
  ]

  const selected = selection.world
  return (
    <div className="flex flex-col gap-4">
      {selection.isReplay ? (
        <>
          <WorldClockControls worldId={selection.worldId} />
          {selection.accounts.length === 0 && !selection.loading && selected?.competition_id == null ? (
            <Callout tone="info" title={`No account in ${selected?.name ?? 'this world'} yet`}>
              Create a paper account in this world to trade in it.{' '}
              <Link to="/simulator/accounts" className="font-medium text-accent-text underline">
                Go to accounts
              </Link>
            </Callout>
          ) : null}
        </>
      ) : (
        <Callout tone="info" title="The live world is selected">
          It follows the real clock, so it has no controls. Select or create a replay world to travel through history at your own pace.
        </Callout>
      )}

      <Card
        flush
        title="Worlds"
        description="Every account lives in one world. The world owns the clock and the prices."
        actions={
          <Button variant="primary" size="sm" leftIcon={<PlusIcon size={14} />} onClick={() => setDialog({ kind: 'create' })}>
            New replay world
          </Button>
        }
      >
        <DataTable
          caption="Worlds"
          phoneBelow={42}
          columns={columns}
          rows={worlds.data}
          rowKey={(row) => row.id}
          loading={worlds.isPending}
          refreshing={worlds.isFetching && !worlds.isPending}
          error={worlds.error ?? undefined}
          onRetry={() => void worlds.refetch()}
          rowLabel={(row) => row.name}
          rowActions={(row) => [
            { label: 'Use this world', onSelect: () => select(row.id), disabled: row.id === selection.worldId },
            ...(row.kind === 'replay' && row.owned
              ? [
                  { label: 'Rename', onSelect: () => setDialog({ kind: 'rename', world: row }) },
                  { label: 'Delete world', tone: 'danger' as const, onSelect: () => setDialog({ kind: 'delete', world: row }) },
                ]
              : []),
          ]}
          empty={<EmptyState title="No worlds" description="The live world appears here once the simulator is running." />}
        />
      </Card>

      {dialog?.kind === 'create' ? (
        <CreateWorldDialog
          onClose={() => setDialog(null)}
          onCreated={(world) => {
            setDialog(null)
            select(world.id)
          }}
        />
      ) : null}
      {dialog?.kind === 'rename' ? <RenameDialog world={dialog.world} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'delete' ? <DeleteWorldDialog world={dialog.world} onClose={() => setDialog(null)} /> : null}
    </div>
  )
}
