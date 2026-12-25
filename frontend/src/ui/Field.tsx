/**
 * Field: a label, an optional hint and an error message wired to one form control.
 * Controls from this kit (Input, Textarea, Select, NumberInput, DateInput, SymbolInput) pick up the id and
 * the ARIA links from context, so `<Field label="Name"><Input /></Field>` is all a form needs.
 */
import { createContext, useContext, useId, type ReactNode } from 'react'

import { cn } from '@/lib/cn'

import { ErrorIcon } from './icons'

interface FieldContextValue {
  id: string
  describedBy: string | undefined
  invalid: boolean
  required: boolean
  labelId: string
}

const FieldContext = createContext<FieldContextValue | null>(null)

export interface FieldProps {
  label: ReactNode
  /** Help text shown under the control. */
  hint?: ReactNode
  /** Validation message; marks the control invalid and is announced to screen readers. */
  error?: ReactNode
  required?: boolean
  /** Shown beside the label, for example "optional". */
  labelAside?: ReactNode
  /** Hide the label visually while keeping it for assistive technology. */
  hideLabel?: boolean
  className?: string
  children: ReactNode
}

export function Field({ label, hint, error, required = false, labelAside, hideLabel = false, className, children }: FieldProps) {
  const id = useId()
  const hintId = hint ? `${id}-hint` : undefined
  const errorId = error ? `${id}-error` : undefined
  const describedBy = [errorId, hintId].filter(Boolean).join(' ') || undefined
  return (
    <FieldContext.Provider value={{ id, describedBy, invalid: Boolean(error), required, labelId: `${id}-label` }}>
      <div className={cn('flex min-w-0 flex-col gap-1', className)}>
        <div className={cn('flex items-baseline justify-between gap-2', hideLabel && 'sr-only')}>
          <label id={`${id}-label`} htmlFor={id} className="text-xs font-medium text-fg">
            {label}
            {required ? (
              <span className="text-danger" aria-hidden="true">
                {' '}
                *
              </span>
            ) : null}
          </label>
          {labelAside ? <span className="text-xs text-subtle">{labelAside}</span> : null}
        </div>
        {children}
        {error ? (
          <p id={errorId} role="alert" className="flex items-start gap-1 text-xs text-danger">
            <ErrorIcon size={14} className="mt-px" />
            <span>{error}</span>
          </p>
        ) : null}
        {hint ? (
          <p id={hintId} className="text-xs text-muted">
            {hint}
          </p>
        ) : null}
      </div>
    </FieldContext.Provider>
  )
}

export interface ControlAria {
  id?: string
  autoFocus?: boolean
  'aria-describedby'?: string
  'aria-invalid'?: boolean | 'true' | 'false' | 'grammar' | 'spelling'
  required?: boolean
}

/** Merge the surrounding Field's wiring into a control's own props (explicit props win). */
export function useFieldControl<T extends ControlAria>(own: T): T {
  const field = useContext(FieldContext)
  // React does not write `autoFocus` into the page: a dialog finds the field it starts in by this mark.
  const props = own.autoFocus ? { ...own, 'data-autofocus': true } : own
  if (!field) return props
  return {
    ...props,
    id: props.id ?? field.id,
    'aria-describedby': [props['aria-describedby'], field.describedBy].filter(Boolean).join(' ') || undefined,
    'aria-invalid': props['aria-invalid'] ?? (field.invalid || undefined),
    required: props.required ?? (field.required || undefined),
  }
}

/** For composite controls (radio groups, switches) that are labelled with `aria-labelledby`. */
export function useFieldLabelId(): string | undefined {
  return useContext(FieldContext)?.labelId
}
