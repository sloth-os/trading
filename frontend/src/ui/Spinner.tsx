import { cn } from '@/lib/cn'

export interface SpinnerProps {
  size?: number
  /** Accessible name; pass an empty string when a nearby label already says what is loading. */
  label?: string
  className?: string
}

export function Spinner({ size = 16, label = 'Loading', className }: SpinnerProps) {
  return (
    <span role={label ? 'status' : undefined} aria-label={label || undefined} aria-hidden={label ? undefined : true} className={cn('inline-flex', className)}>
      <svg width={size} height={size} viewBox="0 0 24 24" fill="none" className="animate-spin" aria-hidden="true" focusable="false">
        <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity="0.25" strokeWidth="3" />
        <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
      </svg>
    </span>
  )
}
