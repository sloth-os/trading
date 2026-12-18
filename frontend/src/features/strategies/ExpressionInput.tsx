/**
 * A one-line editor for the strategy expression language with completion from the function catalogue,
 * the price fields and the names the spec defines (parameters, indicators). An ARIA combobox: arrow keys
 * move through the suggestions, Enter or Tab inserts, Escape closes.
 */
import { createContext, useContext, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react'

import { cn } from '@/lib/cn'
import { Input, type InputProps } from '@/ui'

import { applySuggestion, matchSuggestions, wordAt, type Suggestion } from './spec'

const SuggestionsContext = createContext<readonly Suggestion[]>([])

export const SuggestionsProvider = SuggestionsContext.Provider

const KIND_LABEL: Record<Suggestion['kind'], string> = { function: 'Function', field: 'Price field', parameter: 'Parameter', indicator: 'Indicator', keyword: 'Keyword' }

export interface ExpressionInputProps extends Omit<InputProps, 'value' | 'onChange'> {
  value: string
  onValueChange: (value: string) => void
}

export function ExpressionInput({ value, onValueChange, className, onBlur, ...rest }: ExpressionInputProps) {
  const all = useContext(SuggestionsContext)
  const listId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const [caret, setCaret] = useState<number | null>(null)
  const [active, setActive] = useState(0)
  const matches = useMemo(() => (caret === null ? [] : matchSuggestions(all, wordAt(value, caret).prefix)), [all, value, caret])
  const open = matches.length > 0
  const current = matches[Math.min(active, matches.length - 1)]

  const pick = (suggestion: Suggestion) => {
    const position = caret ?? value.length
    const next = applySuggestion(value, position, suggestion)
    onValueChange(next.text)
    setCaret(next.caret)
    setActive(0)
    requestAnimationFrame(() => {
      inputRef.current?.focus()
      inputRef.current?.setSelectionRange(next.caret, next.caret)
    })
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (!open) return
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      setActive((index) => (index + 1) % matches.length)
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setActive((index) => (index - 1 + matches.length) % matches.length)
    } else if ((event.key === 'Enter' || event.key === 'Tab') && current) {
      event.preventDefault()
      pick(current)
    } else if (event.key === 'Escape') {
      event.preventDefault()
      setCaret(null)
    }
  }

  return (
    <div className="relative min-w-0">
      <Input
        {...rest}
        ref={inputRef}
        value={value}
        role="combobox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-autocomplete="list"
        aria-activedescendant={open && current ? `${listId}-${current.name}` : undefined}
        autoComplete="off"
        autoCapitalize="off"
        spellCheck={false}
        className={cn('font-mono', className)}
        onChange={(event) => {
          onValueChange(event.target.value)
          setCaret(event.target.selectionStart ?? event.target.value.length)
          setActive(0)
        }}
        onKeyDown={handleKeyDown}
        onBlur={(event) => {
          setCaret(null)
          onBlur?.(event)
        }}
      />
      {open ? (
        <ul id={listId} role="listbox" aria-label="Suggestions" className="absolute top-full left-0 z-30 mt-1 max-h-64 w-full min-w-64 overflow-auto rounded-md border border-line-strong bg-surface py-1 shadow-lg">
          {matches.map((suggestion) => {
            const selected = suggestion === current
            return (
              <li
                key={`${suggestion.kind}-${suggestion.name}`}
                id={`${listId}-${suggestion.name}`}
                role="option"
                aria-selected={selected}
                className={cn('flex cursor-pointer flex-col gap-0.5 px-2.5 py-1.5 text-xs', selected && 'bg-accent-soft')}
                // Keep the focus in the input: mousedown would blur it and close the list before the click.
                onMouseDown={(event) => {
                  event.preventDefault()
                  pick(suggestion)
                }}
              >
                <span className="flex items-baseline justify-between gap-3">
                  <span className="font-mono text-sm text-fg">{suggestion.signature}</span>
                  <span className="shrink-0 text-subtle">{KIND_LABEL[suggestion.kind]}</span>
                </span>
                <span className="text-muted">{suggestion.description}</span>
              </li>
            )
          })}
        </ul>
      ) : null}
    </div>
  )
}
