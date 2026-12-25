/**
 * Symbol field with search-as-you-type against `GET /market/search` (an accessible combobox: arrow keys move
 * through the results, Enter picks, Escape closes).
 */
import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'

import { http } from '@/lib/api/client'
import { errorMessage } from '@/lib/api/errors'
import { itemsOf, type Page, type SearchHit } from '@/lib/api/types'
import { cn } from '@/lib/cn'
import { useDebounce } from '@/lib/hooks/useDebounce'
import { marketKeys } from '@/lib/query'

import { SearchIcon } from './icons'
import { Input, type ControlSize } from './Input'
import { Spinner } from './Spinner'

export interface SymbolInputProps {
  /** The symbol text in the field. */
  value: string
  onValueChange: (value: string) => void
  /** Called when a result is picked (or a typed symbol is confirmed with Enter). */
  onSelect?: (hit: SearchHit) => void
  /** Search as of this world (default: the live world). */
  worldId?: number | null
  placeholder?: string
  /** Empty the field after a pick (global search). */
  clearOnSelect?: boolean
  /** The field adds to a list, one symbol after the other: the next may be typed before the hits for the last are there. */
  several?: boolean
  /** Accept a typed symbol that is not in the results. */
  allowFreeText?: boolean
  controlSize?: ControlSize
  disabled?: boolean
  autoFocus?: boolean
  'aria-label'?: string
  id?: string
  className?: string
}

async function searchSymbols(q: string, worldId: number | null | undefined, signal: AbortSignal): Promise<SearchHit[]> {
  const data = await http.get<Page<SearchHit> | SearchHit[]>('/market/search', { query: { q, limit: 10, world_id: worldId ?? undefined }, signal })
  return itemsOf(data)
}

export function SymbolInput({
  value,
  onValueChange,
  onSelect,
  worldId,
  placeholder = 'Search symbols',
  several = false,
  clearOnSelect = several,
  allowFreeText = true,
  controlSize = 'md',
  disabled,
  autoFocus,
  className,
  id,
  ...rest
}: SymbolInputProps) {
  const listId = useId()
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  /** The text for which Enter was pressed before its hits were there. It also counts when the keyboard goes on to the next field. */
  const [confirmed, setConfirmed] = useState<string | null>(null)
  const container = useRef<HTMLDivElement>(null)
  const typed = value.trim()
  const settled = useDebounce(typed, 200)
  const term = confirmed === typed ? typed : settled
  const enabled = (open || confirmed === typed) && term.length > 0

  const search = useQuery({
    queryKey: marketKeys.scope('search', term, worldId ?? null),
    queryFn: ({ signal }) => searchSymbols(term, worldId, signal),
    enabled,
    staleTime: 60_000,
    retry: false,
  })
  // Only what the list shows: the hits of an earlier text are not those of this one.
  const hits = enabled && term === typed ? (search.data ?? []) : []
  const exact = hits.findIndex((hit) => hit.symbol.toUpperCase() === typed.toUpperCase())
  /** The hit that Enter takes: the one moved to, else the symbol that was typed, else the first. */
  const chosen = active >= 0 ? active : exact >= 0 ? exact : hits.length > 0 ? 0 : -1
  /** What is taken with it: without a hit the text as it was typed. */
  const taken: SearchHit | undefined = hits[chosen] ?? (allowFreeText && typed ? { symbol: typed.toUpperCase(), name: '', exchange: '', asset_class: '', currency: '' } : undefined)
  const status = hits.length > 0 ? 'results' : search.isFetching || term !== typed ? 'loading' : search.isError ? 'error' : 'empty'

  useEffect(() => setActive(-1), [term])
  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!container.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [open])

  const pick = (hit: SearchHit) => {
    onValueChange(clearOnSelect ? '' : hit.symbol)
    setOpen(false)
    setActive(-1)
    setConfirmed(null)
    onSelect?.(hit)
  }

  // Whoever types the name of a company and presses Enter at once means its symbol, not the name as a symbol.
  useEffect(() => {
    if (confirmed === null) return
    if (confirmed !== typed) setConfirmed(null)
    else if (status !== 'loading') {
      setConfirmed(null)
      if (taken) pick(taken)
    }
  })

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      setOpen(true)
      if (hits.length > 0) setActive((chosen + 1) % hits.length)
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      if (hits.length > 0) setActive((chosen - 1 + hits.length) % hits.length)
    } else if (event.key === 'Enter' && open && typed && status === 'loading' && confirmed !== typed) {
      event.preventDefault()
      setConfirmed(typed)
    } else if (event.key === 'Enter' && taken) {
      event.preventDefault()
      pick(taken)
    } else if (event.key === 'Escape' && open) {
      event.preventDefault()
      setOpen(false)
      setConfirmed(null)
    }
  }

  const onChange = (text: string) => {
    // The next entry of a list is typed already: the last one is taken as it stands, as with a second Enter.
    const next = several && confirmed === typed && taken && text.startsWith(value) ? text.slice(value.length) : ''
    if (next && taken) pick(taken)
    onValueChange(next || text)
    setOpen(true)
  }

  const showPanel = open && typed.length > 0

  return (
    <div
      ref={container}
      className={cn('relative min-w-0', className)}
      onBlur={(event) => {
        if (event.currentTarget.contains(event.relatedTarget)) return
        setOpen(false)
        if (clearOnSelect && !several) setConfirmed(null) // whoever goes on from a search is not led to another page later
      }}
    >
      <Input
        id={id}
        role="combobox"
        aria-label={rest['aria-label']}
        aria-expanded={showPanel}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showPanel && chosen >= 0 ? `${listId}-${chosen}` : undefined}
        autoComplete="off"
        autoCapitalize="characters"
        spellCheck={false}
        autoFocus={autoFocus}
        disabled={disabled}
        controlSize={controlSize}
        placeholder={placeholder}
        prefix={<SearchIcon size={14} />}
        suffix={showPanel && status === 'loading' ? <Spinner size={14} label="" /> : undefined}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      <div
        id={listId}
        role="listbox"
        aria-label="Matching symbols"
        hidden={!showPanel}
        // A box that scrolls is a stop of the Tab key unless it says otherwise: Tab leaves the field and closes the list.
        tabIndex={-1}
        // The field keeps the focus while the list is scrolled or a hit is chosen with the mouse.
        onMouseDown={(event) => event.preventDefault()}
        className="absolute top-full right-0 left-0 z-30 mt-1 max-h-80 min-w-64 overflow-y-auto rounded-lg border border-line bg-surface p-1 shadow-md"
      >
        {status === 'results'
          ? hits.map((hit, index) => (
              <div
                key={`${hit.symbol}-${index}`}
                id={`${listId}-${index}`}
                role="option"
                aria-selected={index === chosen}
                onClick={() => pick(hit)}
                // Not when the list opens under a mouse that rests: Enter would take what nobody has chosen.
                onPointerMove={() => setActive(index)}
                className={cn('flex cursor-pointer items-baseline gap-2 rounded-sm px-2 py-1.5', index === chosen && 'bg-surface-2')}
              >
                <span className="w-20 shrink-0 font-medium text-fg">{hit.symbol}</span>
                <span className="min-w-0 flex-1 truncate text-muted">{hit.name}</span>
                <span className="shrink-0 text-xs text-subtle">{[hit.exchange, hit.asset_class].filter(Boolean).join(' · ')}</span>
              </div>
            ))
          : null}
        {status === 'loading' ? <p className="px-2 py-1.5 text-sm text-muted">Searching…{confirmed === typed && allowFreeText ? ` Press Enter again to use “${typed}” as typed.` : ''}</p> : null}
        {status === 'empty' ? (
          <p className="px-2 py-1.5 text-sm text-muted">
            No symbols match “{term}”.{allowFreeText ? ' Press Enter to use it as typed.' : ''}
          </p>
        ) : null}
        {status === 'error' ? <p className="px-2 py-1.5 text-sm text-danger">Search failed: {errorMessage(search.error)}</p> : null}
      </div>
      <span role="status" className="sr-only">
        {showPanel && status === 'results' ? `${hits.length} ${hits.length === 1 ? 'result' : 'results'}` : ''}
      </span>
    </div>
  )
}
