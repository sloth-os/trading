import type { InputHTMLAttributes, ReactNode, Ref, SelectHTMLAttributes, TextareaHTMLAttributes } from 'react'

import { cn } from '@/lib/cn'

import { useFieldControl } from './Field'
import { ChevronDownIcon } from './icons'

export const controlClasses =
  'w-full min-w-0 rounded-md border border-control bg-surface text-sm text-fg placeholder:text-subtle ' +
  'transition-colors hover:border-fg/60 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-focus ' +
  'disabled:bg-surface-2 disabled:text-muted disabled:hover:border-control read-only:bg-surface-2 ' +
  'aria-[invalid=true]:border-danger'

export type ControlSize = 'sm' | 'md' | 'lg'
const HEIGHTS: Record<ControlSize, string> = { sm: 'h-7 px-2 text-xs', md: 'h-8 px-2.5', lg: 'h-10 px-3' }

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size' | 'prefix'> {
  controlSize?: ControlSize
  /** Content inside the left edge (an icon, a currency symbol). */
  prefix?: ReactNode
  /** Content inside the right edge (a unit, a button). */
  suffix?: ReactNode
  /** Right-align and use tabular figures. */
  numeric?: boolean
  ref?: Ref<HTMLInputElement>
}

export function Input({ controlSize = 'md', prefix, suffix, numeric = false, className, ref, type, ...rest }: InputProps) {
  const props = useFieldControl(rest)
  const input = (
    <input
      ref={ref}
      type={type ?? 'text'}
      className={cn(
        controlClasses,
        HEIGHTS[controlSize],
        numeric && 'tnum text-right',
        prefix ? 'pl-8' : null,
        suffix ? 'pr-9' : null,
        !prefix && !suffix && className,
      )}
      {...props}
    />
  )
  if (!prefix && !suffix) return input
  return (
    <div className={cn('relative flex w-full min-w-0 items-center', className)}>
      {prefix ? <span className="pointer-events-none absolute left-2.5 flex items-center text-subtle">{prefix}</span> : null}
      {input}
      {suffix ? <span className="absolute right-1.5 flex items-center text-xs text-muted">{suffix}</span> : null}
    </div>
  )
}

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  /** Use the monospace face (JSON, expressions). */
  mono?: boolean
  /** Start with the height of a one-line field and grow with the text, so that nothing is ever cut off. */
  grow?: boolean
  ref?: Ref<HTMLTextAreaElement>
}

/** What decides where the lines of a growing field break: the same for the field and for the copy that measures it. */
const GROW_TEXT = 'col-start-1 row-start-1 border px-2.5 py-[5px] text-sm leading-5'

export function Textarea({ className, mono = false, grow = false, rows = 4, ref, ...rest }: TextareaProps) {
  const props = useFieldControl(rest)
  if (!grow) return <textarea ref={ref} rows={rows} className={cn(controlClasses, 'resize-y px-2.5 py-1.5 leading-5', mono && 'font-mono text-xs', className)} {...props} />
  return (
    <div className="grid grid-cols-[minmax(0,1fr)]">
      {/* An invisible copy of the text gives the cell its height. As generated content it is not part of the page's text. */}
      <div aria-hidden="true" data-text={`${String(props.value ?? '') || (props.placeholder ?? '')} `} className={cn('invisible break-words whitespace-pre-wrap before:content-[attr(data-text)]', GROW_TEXT, className)} />
      <textarea ref={ref} rows={1} className={cn(controlClasses, GROW_TEXT, 'resize-none overflow-hidden', className)} {...props} />
    </div>
  )
}

export interface SelectOption<V extends string = string> {
  value: V
  label: string
  disabled?: boolean
}

export interface SelectProps<V extends string = string> extends Omit<SelectHTMLAttributes<HTMLSelectElement>, 'size' | 'onChange' | 'value'> {
  options: readonly SelectOption<V>[]
  value: V | ''
  onValueChange: (value: V) => void
  /** Shown as the first, empty choice. */
  placeholder?: string
  controlSize?: ControlSize
  ref?: Ref<HTMLSelectElement>
}

/** A native select: the platform's own keyboard, touch and screen-reader behaviour. */
export function Select<V extends string = string>({ options, value, onValueChange, placeholder, controlSize = 'md', className, ref, ...rest }: SelectProps<V>) {
  const props = useFieldControl(rest)
  return (
    <div className={cn('relative w-full min-w-0', className)}>
      <select
        ref={ref}
        value={value}
        onChange={(event) => onValueChange(event.target.value as V)}
        className={cn(controlClasses, HEIGHTS[controlSize], 'appearance-none pr-8')}
        {...props}
      >
        {placeholder !== undefined ? (
          <option value="" disabled={props.required === true}>
            {placeholder}
          </option>
        ) : null}
        {options.map((option) => (
          <option key={option.value} value={option.value} disabled={option.disabled}>
            {option.label}
          </option>
        ))}
      </select>
      <ChevronDownIcon size={14} className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-muted" />
    </div>
  )
}

export interface DateInputProps extends Omit<InputProps, 'type' | 'value' | 'onChange' | 'min' | 'max'> {
  /** `YYYY-MM-DD`, or an empty string. */
  value: string
  onValueChange: (value: string) => void
  min?: string
  max?: string
}

/** A calendar date (`YYYY-MM-DD`), using the browser's date picker. */
export function DateInput({ value, onValueChange, ...rest }: DateInputProps) {
  return <Input type="date" value={value} onChange={(event) => onValueChange(event.target.value)} {...rest} />
}

/** Native date and time field; `value` is `YYYY-MM-DDTHH:MM` without a zone (see `instantFromLocal`). */
export function DateTimeInput({ value, onValueChange, ...rest }: DateInputProps) {
  return <Input type="datetime-local" value={value} onChange={(event) => onValueChange(event.target.value)} {...rest} />
}
