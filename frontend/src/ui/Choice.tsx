/** Checkbox, Switch, RadioGroup and SegmentedControl on Radix primitives. */
import { Checkbox as RCheckbox, RadioGroup as RRadioGroup, Switch as RSwitch } from 'radix-ui'
import { useId, type ReactNode } from 'react'

import { cn } from '@/lib/cn'

import { useFieldLabelId } from './Field'
import { CheckIcon, MinusIcon } from './icons'

export interface CheckboxProps {
  checked: boolean | 'indeterminate'
  onCheckedChange: (checked: boolean) => void
  /** Visible label. Omit only when `aria-label` is given. */
  label?: ReactNode
  description?: ReactNode
  disabled?: boolean
  name?: string
  'aria-label'?: string
  className?: string
}

export function Checkbox({ checked, onCheckedChange, label, description, disabled, name, className, ...rest }: CheckboxProps) {
  const id = useId()
  const box = (
    <RCheckbox.Root
      id={id}
      name={name}
      checked={checked}
      disabled={disabled}
      onCheckedChange={(state) => onCheckedChange(state === true)}
      aria-describedby={description ? `${id}-d` : undefined}
      aria-label={rest['aria-label']}
      className={cn(
        'flex h-4 w-4 shrink-0 items-center justify-center rounded-xs border border-control bg-surface text-accent-fg transition-colors',
        'data-[state=checked]:border-accent data-[state=checked]:bg-accent data-[state=indeterminate]:border-accent data-[state=indeterminate]:bg-accent',
        'disabled:opacity-55',
        !label && className,
      )}
    >
      <RCheckbox.Indicator>{checked === 'indeterminate' ? <MinusIcon size={12} strokeWidth={3} /> : <CheckIcon size={12} strokeWidth={3} />}</RCheckbox.Indicator>
    </RCheckbox.Root>
  )
  if (!label) return box
  return (
    <div className={cn('flex items-start gap-2', className)}>
      <span className="mt-0.5 flex">{box}</span>
      <div className="min-w-0">
        <label htmlFor={id} className={cn('text-sm text-fg', disabled && 'text-muted')}>
          {label}
        </label>
        {description ? (
          <p id={`${id}-d`} className="text-xs text-muted">
            {description}
          </p>
        ) : null}
      </div>
    </div>
  )
}

export interface SwitchProps {
  checked: boolean
  onCheckedChange: (checked: boolean) => void
  label?: ReactNode
  description?: ReactNode
  disabled?: boolean
  'aria-label'?: string
  className?: string
}

export function Switch({ checked, onCheckedChange, label, description, disabled, className, ...rest }: SwitchProps) {
  const id = useId()
  const control = (
    <RSwitch.Root
      id={id}
      checked={checked}
      disabled={disabled}
      onCheckedChange={onCheckedChange}
      aria-label={rest['aria-label']}
      aria-describedby={description ? `${id}-d` : undefined}
      className={cn(
        'relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border border-control bg-surface-3 transition-colors',
        'data-[state=checked]:border-accent data-[state=checked]:bg-accent disabled:opacity-55',
        !label && className,
      )}
    >
      <RSwitch.Thumb className="block h-3.5 w-3.5 translate-x-0.5 rounded-full bg-white shadow-sm transition-transform data-[state=checked]:translate-x-[18px]" />
    </RSwitch.Root>
  )
  if (!label) return control
  return (
    <div className={cn('flex items-start justify-between gap-4', className)}>
      <div className="min-w-0">
        <label htmlFor={id} className="text-sm font-medium text-fg">
          {label}
        </label>
        {description ? (
          <p id={`${id}-d`} className="text-xs text-muted">
            {description}
          </p>
        ) : null}
      </div>
      {control}
    </div>
  )
}

export interface ChoiceOption<V extends string = string> {
  value: V
  label: ReactNode
  description?: ReactNode
  disabled?: boolean
}

export interface RadioGroupProps<V extends string = string> {
  value: V
  onValueChange: (value: V) => void
  options: readonly ChoiceOption<V>[]
  /** Names the group when it is not inside a `Field`. */
  'aria-label'?: string
  orientation?: 'vertical' | 'horizontal'
  disabled?: boolean
  name?: string
  className?: string
}

export function RadioGroup<V extends string = string>({ value, onValueChange, options, orientation = 'vertical', disabled, name, className, ...rest }: RadioGroupProps<V>) {
  const id = useId()
  const labelledBy = useFieldLabelId()
  return (
    <RRadioGroup.Root
      value={value}
      onValueChange={(next) => onValueChange(next as V)}
      orientation={orientation}
      disabled={disabled}
      name={name}
      aria-label={rest['aria-label']}
      aria-labelledby={rest['aria-label'] ? undefined : labelledBy}
      className={cn('flex gap-x-5 gap-y-2', orientation === 'vertical' ? 'flex-col' : 'flex-row flex-wrap', className)}
    >
      {options.map((option) => {
        const itemId = `${id}-${option.value}`
        return (
          <div key={option.value} className="flex items-start gap-2">
            <RRadioGroup.Item
              id={itemId}
              value={option.value}
              disabled={option.disabled}
              aria-describedby={option.description ? `${itemId}-d` : undefined}
              className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-control bg-surface data-[state=checked]:border-accent disabled:opacity-55"
            >
              <RRadioGroup.Indicator className="h-2 w-2 rounded-full bg-accent" />
            </RRadioGroup.Item>
            <div className="min-w-0">
              <label htmlFor={itemId} className="text-sm text-fg">
                {option.label}
              </label>
              {option.description ? (
                <p id={`${itemId}-d`} className="text-xs text-muted">
                  {option.description}
                </p>
              ) : null}
            </div>
          </div>
        )
      })}
    </RRadioGroup.Root>
  )
}

export interface SegmentedControlProps<V extends string = string> {
  value: V
  onValueChange: (value: V) => void
  options: readonly { value: V; label: ReactNode; disabled?: boolean; title?: string }[]
  'aria-label'?: string
  size?: 'sm' | 'md'
  className?: string
}

/** A compact single choice (chart ranges, view modes). Radio semantics: arrow keys move the selection. */
export function SegmentedControl<V extends string = string>({ value, onValueChange, options, size = 'md', className, ...rest }: SegmentedControlProps<V>) {
  const labelledBy = useFieldLabelId()
  return (
    <RRadioGroup.Root
      value={value}
      onValueChange={(next) => onValueChange(next as V)}
      orientation="horizontal"
      aria-label={rest['aria-label']}
      aria-labelledby={rest['aria-label'] ? undefined : labelledBy}
      className={cn('inline-flex max-w-full items-center gap-0.5 overflow-x-auto rounded-md border border-line bg-surface-2 p-0.5', className)}
    >
      {options.map((option) => (
        <RRadioGroup.Item
          key={option.value}
          value={option.value}
          disabled={option.disabled}
          title={option.title}
          className={cn(
            'rounded-sm font-medium whitespace-nowrap text-muted transition-colors hover:text-fg disabled:opacity-55',
            'data-[state=checked]:bg-surface data-[state=checked]:text-fg data-[state=checked]:shadow-sm',
            size === 'sm' ? 'h-6 px-2 text-xs' : 'h-7 px-2.5 text-xs',
          )}
        >
          {option.label}
        </RRadioGroup.Item>
      ))}
    </RRadioGroup.Root>
  )
}
