/** Building blocks of the strategy form: issue lookup by JSON path, labelled fields and number inputs. */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

import { dec, tryDecimal } from '@/lib/format'
import { Field, NumberInput, WarningIcon, type NumberInputProps } from '@/ui'

import { isAtOrBelow, issuesAt, pathSegments } from './spec'
import type { Issue } from './types'

const IssuesContext = createContext<readonly Issue[]>([])

export function IssuesProvider({ issues, children }: { issues: readonly Issue[]; children: ReactNode }) {
  return <IssuesContext.Provider value={issues}>{children}</IssuesContext.Provider>
}

/** Validation issues at a JSON path (and below it unless `exact`). */
export function useIssues(path: string, exact = false): { errors: Issue[]; warnings: Issue[] } {
  const all = useContext(IssuesContext)
  return useMemo(() => {
    const found = issuesAt(all, path, exact)
    return { errors: found.filter((issue) => issue.level === 'error'), warnings: found.filter((issue) => issue.level === 'warning') }
  }, [all, path, exact])
}

function Messages({ issues }: { issues: readonly Issue[] }) {
  if (issues.length === 1) return <>{issues[0]?.message}</>
  return (
    <span className="flex flex-col gap-0.5">
      {issues.map((issue, index) => (
        <span key={index}>{issue.message}</span>
      ))}
    </span>
  )
}

export function WarningText({ issues }: { issues: readonly Issue[] }) {
  if (issues.length === 0) return null
  return (
    <p className="flex items-start gap-1 text-xs text-warning">
      <WarningIcon size={14} className="mt-px shrink-0" />
      <span className="text-fg">
        <span className="sr-only">Warning: </span>
        <Messages issues={issues} />
      </span>
    </p>
  )
}

export interface SpecFieldProps {
  /** JSON path the control edits; validation issues at this path are shown under it. */
  path: string
  label: ReactNode
  hint?: ReactNode
  /** Show only issues on the path itself, not below it. */
  exact?: boolean
  hideLabel?: boolean
  labelAside?: ReactNode
  className?: string
  children: ReactNode
}

/** A labelled control bound to a JSON path of the spec. The issue list can focus it by that path. */
export function SpecField({ path, label, hint, exact = false, hideLabel, labelAside, className, children }: SpecFieldProps) {
  const { errors, warnings } = useIssues(path, exact)
  return (
    <div data-spec-path={path} className={className}>
      <Field label={label} hint={hint} hideLabel={hideLabel} labelAside={labelAside} error={errors.length > 0 ? <Messages issues={errors} /> : undefined}>
        {children}
      </Field>
      <WarningText issues={warnings} />
    </div>
  )
}

/** Move the keyboard focus to the form control closest to a JSON path. Returns false when none is mounted. */
export function focusSpecPath(root: ParentNode, path: string): boolean {
  let best: HTMLElement | null = null
  let depth = -1
  for (const element of root.querySelectorAll<HTMLElement>('[data-spec-path]')) {
    const own = element.dataset.specPath ?? '$'
    const length = pathSegments(own).length
    if (isAtOrBelow(path, own) && length > depth) {
      best = element
      depth = length
    }
  }
  if (!best) return false
  const control = best.matches('input, textarea, select, button') ? best : best.querySelector<HTMLElement>('input, textarea, select, button')
  const target = control ?? best
  target.scrollIntoView?.({ block: 'center', behavior: 'auto' })
  target.focus()
  return true
}

function numberToText(value: number | null | undefined, percent: boolean): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return ''
  const parsed = tryDecimal(String(value))
  if (!parsed) return String(value)
  return dec.toPlainString(dec.stripZeros(percent ? dec.mul(parsed, '100') : parsed))
}

function textToNumber(text: string, percent: boolean): number | null {
  const parsed = tryDecimal(text)
  if (!parsed) return null
  if (!percent) return Number(dec.toPlainString(parsed))
  const fraction = dec.div(parsed, '100', 10)
  return fraction ? Number(dec.toPlainString(dec.stripZeros(fraction))) : null
}

export interface NumberFieldProps extends Omit<NumberInputProps, 'value' | 'onValueChange' | 'maxDecimals'> {
  value: number | null | undefined
  /** Null when the field is emptied. */
  onChange: (value: number | null) => void
  integer?: boolean
  /** The spec stores a fraction (0.08); the field shows and takes a percentage (8). */
  percent?: boolean
}

/**
 * A number of the spec (an analytic value, not ledger money). The typed text is kept while it means the
 * same number, so "0." or "1.50" are not rewritten under the cursor.
 */
export function NumberField({ value, onChange, integer = false, percent = false, suffix, ...rest }: NumberFieldProps) {
  const [text, setText] = useState(() => numberToText(value, percent))
  useEffect(() => {
    setText((current) => (textToNumber(current, percent) === (value ?? null) ? current : numberToText(value, percent)))
  }, [value, percent])
  return (
    <NumberInput
      {...rest}
      value={text}
      maxDecimals={integer ? 0 : 8}
      suffix={suffix ?? (percent ? '%' : undefined)}
      onValueChange={(next) => {
        setText(next)
        onChange(textToNumber(next, percent))
      }}
    />
  )
}
