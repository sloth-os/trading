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
  clearOnSelect = false,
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
  const container = useRef<HTMLDivElement>(null)
  const term = useDebounce(value.trim(), 200)
  const enabled = open && term.length > 0

  const search = useQuery({
    queryKey: marketKeys.scope('search', term, worldId ?? null),
    queryFn: ({ signal }) => searchSymbols(term, worldId, signal),
    enabled,
    staleTime: 60_000,
    retry: false,
  })
  const hits = enabled ? (search.data ?? []) : []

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
    onSelect?.(hit)
  }

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      setOpen(true)
      setActive((index) => (hits.length === 0 ? -1 : (index + 1) % hits.length))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setActive((index) => (hits.length === 0 ? -1 : (index - 1 + hits.length) % hits.length))
    } else if (event.key === 'Enter') {
      const hit = hits[active] ?? (hits.length > 0 && hits[0]?.symbol.toUpperCase() === value.trim().toUpperCase() ? hits[0] : undefined)
      if (hit) {
        event.preventDefault()
        pick(hit)
      } else if (allowFreeText && value.trim()) {
        event.preventDefault()
        pick({ symbol: value.trim().toUpperCase(), name: '', exchange: '', asset_class: '', currency: '' })
      }
    } else if (event.key === 'Escape' && open) {
      event.preventDefault()
      setOpen(false)
    }
  }

  const showPanel = open && value.trim().length > 0
  const status = search.isError ? 'error' : search.isFetching || term !== value.trim() ? 'loading' : hits.length === 0 ? 'empty' : 'results'

  return (
    <div ref={container} className={cn('relative min-w-0', className)}>
      <Input
        id={id}
        role="combobox"
        aria-label={rest['aria-label']}
        aria-expanded={showPanel}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={active >= 0 ? `${listId}-${active}` : undefined}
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
        onChange={(event) => {
          onValueChange(event.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      <div
        id={listId}
        role="listbox"
        aria-label="Matching symbols"
        hidden={!showPanel}
        className="absolute top-full right-0 left-0 z-30 mt-1 max-h-80 min-w-64 overflow-y-auto rounded-lg border border-line bg-surface p-1 shadow-md"
      >
        {status === 'results'
          ? hits.map((hit, index) => (
              <div
                key={`${hit.symbol}-${index}`}
                id={`${listId}-${index}`}
                role="option"
                aria-selected={index === active}
                onPointerDown={(event) => event.preventDefault()}
                onClick={() => pick(hit)}
                onPointerEnter={() => setActive(index)}
                className={cn('flex cursor-pointer items-baseline gap-2 rounded-sm px-2 py-1.5', index === active && 'bg-surface-2')}
              >
                <span className="w-20 shrink-0 font-medium text-fg">{hit.symbol}</span>
                <span className="min-w-0 flex-1 truncate text-muted">{hit.name}</span>
                <span className="shrink-0 text-xs text-subtle">{[hit.exchange, hit.asset_class].filter(Boolean).join(' · ')}</span>
              </div>
            ))
          : null}
        {status === 'loading' ? <p className="px-2 py-1.5 text-sm text-muted">Searching…</p> : null}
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
