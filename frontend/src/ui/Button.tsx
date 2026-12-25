import { Slot } from 'radix-ui'
import type { ButtonHTMLAttributes, MouseEvent, ReactNode, Ref } from 'react'

import { cn } from '@/lib/cn'

import { Spinner } from './Spinner'

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'danger-ghost' | 'link'
export type ButtonSize = 'sm' | 'md' | 'lg'

const VARIANTS: Record<ButtonVariant, string> = {
  primary: 'bg-accent text-accent-fg border-transparent hover:bg-accent-hover',
  secondary: 'bg-surface text-fg border-line-strong hover:bg-surface-2',
  ghost: 'bg-transparent text-fg border-transparent hover:bg-surface-2',
  danger: 'bg-danger-solid text-white border-transparent hover:bg-danger-solid-hover',
  'danger-ghost': 'bg-transparent text-danger border-transparent hover:bg-danger-soft',
  link: 'bg-transparent text-accent-text border-transparent underline-offset-2 hover:underline !h-auto !px-0',
}

const SIZES: Record<ButtonSize, string> = {
  sm: 'h-7 px-2.5 text-xs gap-1.5',
  md: 'h-8 px-3 text-sm gap-2',
  lg: 'h-10 px-4 text-sm gap-2',
}

export function buttonClasses(variant: ButtonVariant = 'secondary', size: ButtonSize = 'md', className?: string): string {
  return cn(
    'inline-flex shrink-0 items-center justify-center rounded-md border font-medium whitespace-nowrap select-none transition-colors',
    'disabled:opacity-55 aria-disabled:opacity-55',
    SIZES[size],
    VARIANTS[variant],
    className,
  )
}

function refuse(event: MouseEvent) {
  event.preventDefault()
  event.stopPropagation()
}

/**
 * A button that waits for an answer takes no clicks (nor the Enter key of its form), but it stays focusable: a
 * disabled one would drop the keyboard focus, and whoever pressed it would start again at the top of the page.
 * A double click sends a form once: its second click can come before `loading` is on the page.
 */
function blocking({ loading, disabled, onClick, type }: Pick<ButtonProps, 'loading' | 'disabled' | 'onClick' | 'type'>) {
  if (loading) return { 'aria-disabled': true, 'aria-busy': true, onClick: refuse }
  if (type !== 'submit') return { disabled, onClick }
  return { disabled, onClick: (event: MouseEvent<HTMLButtonElement>) => (event.detail > 1 ? refuse(event) : onClick?.(event)) }
}

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant
  size?: ButtonSize
  /** Shows a spinner, sets `aria-busy` and blocks clicks. */
  loading?: boolean
  leftIcon?: ReactNode
  rightIcon?: ReactNode
  /** Render the child element (for example a router `Link`) with the button's look. */
  asChild?: boolean
  ref?: Ref<HTMLButtonElement>
}

export function Button({
  variant = 'secondary',
  size = 'md',
  loading = false,
  leftIcon,
  rightIcon,
  asChild = false,
  className,
  children,
  disabled,
  onClick,
  type,
  ref,
  ...rest
}: ButtonProps) {
  if (asChild) {
    return (
      <Slot.Root ref={ref} className={buttonClasses(variant, size, className)} onClick={onClick} {...rest}>
        {leftIcon}
        <Slot.Slottable>{children}</Slot.Slottable>
        {rightIcon}
      </Slot.Root>
    )
  }
  return (
    <button
      ref={ref}
      type={type ?? 'button'}
      className={buttonClasses(variant, size, className)}
      {...rest}
      {...blocking({ loading, disabled, onClick, type })}
    >
      {loading ? <Spinner size={14} label="" /> : leftIcon}
      {children}
      {rightIcon}
    </button>
  )
}

export interface IconButtonProps extends Omit<ButtonProps, 'leftIcon' | 'rightIcon' | 'children' | 'asChild'> {
  /** Required: the accessible name, also used as the tooltip by callers that wrap it. */
  label: string
  icon: ReactNode
}

const ICON_SIZES: Record<ButtonSize, string> = { sm: 'h-7 w-7', md: 'h-8 w-8', lg: 'h-10 w-10' }

export function IconButton({ label, icon, variant = 'ghost', size = 'md', loading = false, className, disabled, onClick, type, ref, ...rest }: IconButtonProps) {
  return (
    <button
      ref={ref}
      type={type ?? 'button'}
      aria-label={label}
      title={rest.title ?? label}
      className={cn(buttonClasses(variant, size), '!px-0', ICON_SIZES[size], className)}
      {...rest}
      {...blocking({ loading, disabled, onClick, type })}
    >
      {loading ? <Spinner size={14} label="" /> : icon}
    </button>
  )
}
