/** Add one or many symbols to an existing watchlist or to a new one. */
import { useState, type FormEvent } from 'react'

import { errorMessage } from '@/lib/api'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Dialog, Field, Input, Select, useToast } from '@/ui'

import { useWatchlistMutations, useWatchlists } from './api'

const NEW_LIST = 'new'

export function AddToWatchlistDialog({ symbols, onClose }: { symbols: readonly string[]; onClose: () => void }) {
  const lists = useWatchlists()
  const { addSymbols } = useWatchlistMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [choice, setChoice] = useState<string | null>(null)
  const [name, setName] = useState('')
  const all = lists.data ?? []
  const target = choice ?? (all[0] ? String(all[0].id) : NEW_LIST)
  const what = symbols.length === 1 ? (symbols[0] as string) : `${symbols.length} symbols`

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const addition = { target: target === NEW_LIST ? { name: name.trim() } : { id: Number(target) }, symbols }
    announce(addSymbols.mutateAsync(addition, { onSuccess: onClose }), { onSuccess: (list) => toast.success(`${what} added to ${list.name}`), onError: whenGone((error) => toast.error(`Could not add ${what} to the watchlist`, error)) })
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Add ${what} to a watchlist`}
      description={symbols.length > 1 ? 'Symbols the list already holds are kept once.' : undefined}
      size="sm"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="add-to-watchlist" loading={addSymbols.isPending} disabled={lists.isPending || (target === NEW_LIST && !name.trim())}>
            Add to watchlist
          </Button>
        </>
      }
    >
      <form id="add-to-watchlist" onSubmit={submit} className="flex flex-col gap-3">
        <Field label="Watchlist">
          <Select value={target} onValueChange={setChoice} disabled={lists.isPending} options={[...all.map((list) => ({ value: String(list.id), label: list.name })), { value: NEW_LIST, label: 'New watchlist' }]} />
        </Field>
        {target === NEW_LIST ? (
          <Field label="Name" required>
            <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={64} />
          </Field>
        ) : null}
        {lists.error || addSymbols.error ? <Callout tone="danger">{errorMessage(addSymbols.error ?? lists.error)}</Callout> : null}
      </form>
    </Dialog>
  )
}
