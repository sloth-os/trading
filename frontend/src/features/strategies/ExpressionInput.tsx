/**
 * An editor for the strategy expression language with completion from the function catalogue, the price fields
 * and the names the spec defines (parameters, indicators): arrow keys move through the suggestions, Enter or Tab
 * inserts, Escape closes. ARIA in HTML allows no other role than textbox for a textarea, so the list is announced
 * with what a textbox supports, and the number of suggestions with a polite message.
 *
 * An expression is one line of text. The field wraps it and grows with it, so all of it can be read; the keyboard
 * behaves as in a one-line field.
 */
import { createContext, useContext, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'

import { cn } from '@/lib/cn'
import { Textarea, type TextareaProps } from '@/ui'

import { applySuggestion, matchSuggestions, wordAt, type Suggestion } from './spec'

const SuggestionsContext = createContext<readonly Suggestion[]>([])

export const SuggestionsProvider = SuggestionsContext.Provider

const KIND_LABEL: Record<Suggestion['kind'], string> = { function: 'Function', field: 'Price field', parameter: 'Parameter', indicator: 'Indicator', keyword: 'Keyword' }

export interface ExpressionInputProps extends Omit<TextareaProps, 'value' | 'onChange' | 'rows' | 'mono' | 'grow'> {
  value: string
  onValueChange: (value: string) => void
}

/** One space for one line break: the position in an error message still counts the same characters. */
const onOneLine = (text: string): string => text.replace(/\n/g, ' ')

/** What Enter does in a one-line field: press the form's submit button, unless it is disabled. */
function submitForm(form: HTMLFormElement | null) {
  form?.querySelector<HTMLButtonElement>('button[type="submit"]')?.click()
}

export function ExpressionInput({ value, onValueChange, className, onBlur, ...rest }: ExpressionInputProps) {
  const all = useContext(SuggestionsContext)
  const listId = useId()
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const [caret, setCaret] = useState<number | null>(null)
  const [active, setActive] = useState(0)
  const [inserted, setInserted] = useState<{ caret: number } | null>(null)
  const matches = useMemo(() => (caret === null ? [] : matchSuggestions(all, wordAt(value, caret).prefix)), [all, value, caret])
  const open = matches.length > 0
  const current = matches[Math.min(active, matches.length - 1)]

  const pick = (suggestion: Suggestion) => {
    const position = caret ?? value.length
    const next = applySuggestion(value, position, suggestion)
    onValueChange(next.text)
    setCaret(next.caret)
    setActive(0)
    setInserted({ caret: next.caret })
  }

  // With the render that shows the inserted text, so that the next key already finds the caret in its place.
  useLayoutEffect(() => {
    if (!inserted) return
    inputRef.current?.focus()
    inputRef.current?.setSelectionRange(inserted.caret, inserted.caret)
  }, [inserted])

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!open) {
      if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
        event.preventDefault()
        submitForm(event.currentTarget.form)
      }
      return
    }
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
      <Textarea
        {...rest}
        ref={inputRef}
        grow
        value={value}
        aria-controls={open ? listId : undefined}
        aria-autocomplete="list"
        aria-activedescendant={open && current ? `${listId}-${current.name}` : undefined}
        autoComplete="off"
        autoCapitalize="off"
        spellCheck={false}
        className={cn('font-mono', className)}
        onChange={(event) => {
          const field = event.target
          const caretNow = field.selectionStart
          const text = onOneLine(field.value)
          if (text !== field.value) {
            // Put into the field here, or the caret would jump to the end with the next render.
            field.value = text
            field.setSelectionRange(caretNow, caretNow)
          }
          onValueChange(text)
          setCaret(caretNow)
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
      <span role="status" className="sr-only">
        {open ? `${matches.length} ${matches.length === 1 ? 'suggestion' : 'suggestions'}, arrow keys to choose` : ''}
      </span>
    </div>
  )
}
