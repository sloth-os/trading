/** The user's watchlists with quotes as of the selected world: create, rename, delete, add and remove symbols. */
import { useMemo, useState, type FormEvent } from 'react'
import { Link } from 'react-router'

import { errorMessage } from '@/lib/api'
import { formatPrice } from '@/lib/format'
import { useLocalSetting, useSession } from '@/lib/hooks'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Card, Change, CloseIcon, DataTable, Dialog, DropdownMenu, EmptyState, Field, IconButton, Input, MoreIcon, PlusIcon, Select, SymbolInput, keepPlace, useConfirm, useToast, type Column } from '@/ui'

import type { Watchlist } from '../trade/types'
import { useQuotes, useWatchlistMutations, useWatchlists } from './api'

type Item = Watchlist['items'][number]

interface NameDialogProps {
  title: string
  initial: string
  submitLabel: string
  pending: boolean
  error: unknown
  /** Heads the notice of a failure that arrives after the dialog was closed. */
  failure: string
  onSubmit: (name: string) => Promise<unknown>
  onClose: () => void
}

function NameDialog({ title, initial, submitLabel, pending, error, failure, onSubmit, onClose }: NameDialogProps) {
  const [name, setName] = useState(initial)
  const toast = useToast()
  const whenGone = useWhenGone()
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (name.trim()) announce(onSubmit(name.trim()), { onError: whenGone((reason) => toast.error(failure, reason)) })
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={title}
      size="sm"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="watchlist-name" loading={pending} disabled={!name.trim()}>
            {submitLabel}
          </Button>
        </>
      }
    >
      <form id="watchlist-name" onSubmit={submit} className="flex flex-col gap-3">
        <Field label="Name" required>
          <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} autoFocus />
        </Field>
        {error ? <Callout tone="danger">{errorMessage(error)}</Callout> : null}
      </form>
    </Dialog>
  )
}

export interface WatchlistPanelProps {
  worldId: number | null
  /** Dashboard variant: fewer columns. */
  compact?: boolean
  className?: string
}

export function WatchlistPanel({ worldId, compact = false, className }: WatchlistPanelProps) {
  const { user } = useSession()
  const lists = useWatchlists()
  const mutations = useWatchlistMutations()
  const confirm = useConfirm()
  const toast = useToast()
  const [storedId, setStoredId] = useLocalSetting<number | null>('markets.watchlist', null, { userId: user?.id, validate: (value): value is number | null => value === null || typeof value === 'number' })
  const [dialog, setDialog] = useState<'create' | 'rename' | null>(null)
  const [term, setTerm] = useState('')

  const all = lists.data ?? []
  const current = all.find((list) => list.id === storedId) ?? all[0] ?? null
  const symbols = useMemo(() => (current?.items ?? []).map((item) => item.symbol), [current])
  const quotes = useQuotes(symbols, worldId)

  const add = (symbol: string) => {
    if (!current || !symbol) return
    announce(mutations.addSymbol.mutateAsync({ id: current.id, symbol: symbol.toUpperCase() }), { onError: (error) => toast.error(`Could not add ${symbol.toUpperCase()}`, error) })
  }

  const removeList = async () => {
    if (!current) return
    const ok = await confirm({ title: `Delete the watchlist “${current.name}”?`, description: 'The list and its symbols are removed. This cannot be undone.', confirmLabel: 'Delete watchlist', tone: 'danger' })
    if (!ok) return
    announce(mutations.remove.mutateAsync(current.id, { onSuccess: () => setStoredId(null) }), { onError: (error) => toast.error('Could not delete the watchlist', error) })
  }

  const columns: Column<Item>[] = [
    {
      id: 'symbol',
      header: 'Symbol',
      nowrap: true,
      cell: (row) => (
        <Link to={`/markets/${encodeURIComponent(row.symbol)}`} className="font-medium text-accent-text hover:underline">
          {row.symbol}
        </Link>
      ),
    },
    { id: 'name', header: 'Name', hideBelow: 'md', cell: (row) => <span className="text-muted">{row.name}</span> },
    {
      id: 'price',
      header: 'Last',
      align: 'right',
      cell: (row) => {
        const quote = quotes.bySymbol.get(row.symbol)
        if (quote) return formatPrice(quote.price)
        return quotes.data?.missing.includes(row.symbol) ? <span title="No data in this world">—</span> : '—'
      },
    },
    { id: 'change', header: 'Change', align: 'right', cell: (row) => <Change value={quotes.bySymbol.get(row.symbol)?.change_pct} kind="percent" /> },
    {
      id: 'remove',
      header: <span className="sr-only">Remove</span>,
      headerLabel: 'Remove',
      align: 'right',
      cell: (row) => (
        <IconButton
          ref={keepPlace}
          size="sm"
          label={`Remove ${row.symbol} from ${current?.name ?? 'the list'}`}
          icon={<CloseIcon size={14} />}
          onClick={() => current && announce(mutations.removeSymbol.mutateAsync({ id: current.id, symbol: row.symbol }), { onError: (error) => toast.error(`Could not remove ${row.symbol}`, error) })}
        />
      ),
    },
  ]

  return (
    <Card
      flush
      title="Watchlist"
      className={className}
      actions={
        <div className="flex min-w-0 items-center gap-1.5">
          {all.length > 1 && current ? (
            <Select aria-label="Watchlist" controlSize="sm" value={String(current.id)} onValueChange={(value) => setStoredId(Number(value))} options={all.map((list) => ({ value: String(list.id), label: list.name }))} className="max-w-40" />
          ) : current ? (
            <span className="min-w-0 text-xs wrap-anywhere text-muted">{current.name}</span>
          ) : null}
          <DropdownMenu
            trigger={<IconButton size="sm" label="Watchlist actions" icon={<MoreIcon size={16} />} />}
            items={[
              { label: 'New watchlist', icon: <PlusIcon size={14} />, onSelect: () => setDialog('create') },
              ...(current ? [{ label: 'Rename', onSelect: () => setDialog('rename') }, { label: 'Delete', tone: 'danger' as const, onSelect: () => void removeList() }] : []),
            ]}
          />
        </div>
      }
    >
      {current ? (
        <div className="border-b border-line px-3 py-2">
          <SymbolInput
            key={current.id} // what is still being looked up belongs to the list it was typed for
            aria-label={`Add a symbol to ${current.name}`}
            placeholder="Add a symbol"
            controlSize="sm"
            value={term}
            onValueChange={setTerm}
            worldId={worldId}
            several
            onSelect={(hit) => add(hit.symbol)}
          />
        </div>
      ) : null}
      <DataTable
        caption={current ? `Watchlist ${current.name}` : 'Watchlist'}
        columns={compact ? columns.filter((column) => column.id !== 'name') : columns}
        rows={lists.data ? (current?.items ?? []) : undefined}
        rowKey={(row) => row.symbol}
        loading={lists.isPending}
        error={lists.error ?? quotes.error ?? undefined}
        onRetry={() => void (lists.error ? lists.refetch() : quotes.refetch())}
        dense
        empty={
          current ? (
            <EmptyState compact title="This list is empty" description="Search for a symbol above to add it." />
          ) : (
            <EmptyState
              compact
              title="No watchlist yet"
              description="A watchlist keeps the symbols you follow in one place, with their latest prices."
              action={
                <Button variant="primary" size="sm" onClick={() => setDialog('create')}>
                  Create a watchlist
                </Button>
              }
            />
          )
        }
      />
      {dialog === 'create' ? (
        <NameDialog
          title="New watchlist"
          initial=""
          submitLabel="Create watchlist"
          pending={mutations.create.isPending}
          error={mutations.create.error}
          onClose={() => (mutations.create.reset(), setDialog(null))}
          failure="The watchlist was not created"
          onSubmit={(name) => mutations.create.mutateAsync({ name }, { onSuccess: (list) => (setStoredId(list.id), setDialog(null)) })}
        />
      ) : null}
      {dialog === 'rename' && current ? (
        <NameDialog
          title="Rename watchlist"
          initial={current.name}
          submitLabel="Save name"
          pending={mutations.rename.isPending}
          error={mutations.rename.error}
          onClose={() => (mutations.rename.reset(), setDialog(null))}
          failure="The watchlist was not renamed"
          onSubmit={(name) => mutations.rename.mutateAsync({ id: current.id, name }, { onSuccess: () => setDialog(null) })}
        />
      ) : null}
    </Card>
  )
}
