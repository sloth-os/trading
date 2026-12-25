/** Static display pieces: Badge, Card, StatTile, Skeleton, EmptyState, ErrorState, KeyValueList, Change, Time. */
import { createContext, useContext, useEffect, useLayoutEffect, useRef, type HTMLAttributes, type ReactNode } from 'react'

import { ApiError, NO_ANSWER } from '@/lib/api/errors'
import { cn } from '@/lib/cn'
import { formatDate, formatDateTime, formatInExchangeZone, formatRelative, isSameClock, toDate, zoneAbbreviation, type DateInput } from '@/lib/format/datetime'
import type { DecimalInput } from '@/lib/format/decimal'
import { formatChange, type ChangeFormatOptions } from '@/lib/format/number'
import { usePreferences } from '@/lib/preferences'

import { Button } from './Button'
import { ErrorIcon, InboxIcon, InfoIcon, RefreshIcon, SuccessIcon, WarningIcon, type IconComponent } from './icons'
import { keepPlace } from './keepPlace'

export type Tone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger' | 'info'

const BADGE_TONES: Record<Tone, string> = {
  neutral: 'bg-surface-2 text-muted border-line',
  accent: 'bg-accent-soft text-accent-text border-transparent',
  info: 'bg-accent-soft text-accent-text border-transparent',
  success: 'bg-success-soft text-success border-transparent',
  warning: 'bg-warning-soft text-warning border-transparent',
  danger: 'bg-danger-soft text-danger border-transparent',
}

const TONE_ICONS: Partial<Record<Tone, IconComponent>> = { success: SuccessIcon, warning: WarningIcon, danger: ErrorIcon, info: InfoIcon }

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: Tone
  /** Show the tone's icon so state is not carried by colour alone (on for status tones by default). */
  icon?: boolean | ReactNode
}

export function Badge({ tone = 'neutral', icon, className, children, ...rest }: BadgeProps) {
  const ToneIcon = TONE_ICONS[tone]
  const showDefault = icon === true || (icon === undefined && tone !== 'neutral' && tone !== 'accent')
  return (
    <span className={cn('inline-flex h-5 items-center gap-1 rounded-sm border px-1.5 text-xs font-medium whitespace-nowrap', BADGE_TONES[tone], className)} {...rest}>
      {showDefault && ToneIcon ? <ToneIcon size={12} /> : typeof icon !== 'boolean' ? icon : null}
      {children}
    </span>
  )
}

export interface CardProps extends Omit<HTMLAttributes<HTMLElement>, 'title'> {
  title?: ReactNode
  description?: ReactNode
  /** Controls on the right of the header. */
  actions?: ReactNode
  /** Remove the body padding (for tables and charts that run edge to edge). */
  flush?: boolean
  footer?: ReactNode
  as?: 'section' | 'div' | 'article'
}

export function Card({ title, description, actions, flush = false, footer, as: Tag = 'section', className, children, ...rest }: CardProps) {
  return (
    <Tag className={cn('min-w-0 rounded-lg border border-line bg-surface shadow-sm', className)} {...rest}>
      {title || actions ? (
        <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 border-b border-line px-4 py-3">
          <div className="min-w-0">
            {title ? <h2 className="text-sm font-semibold text-fg">{title}</h2> : null}
            {description ? <p className="mt-0.5 text-xs text-muted">{description}</p> : null}
          </div>
          {actions ? <div className="flex min-w-0 flex-wrap items-center gap-2">{actions}</div> : null}
        </header>
      ) : null}
      <div className={flush ? undefined : 'p-4'}>{children}</div>
      {footer ? <footer className="border-t border-line px-4 py-3 text-xs text-muted">{footer}</footer> : null}
    </Tag>
  )
}

export interface ChangeProps extends ChangeFormatOptions {
  value: DecimalInput | null | undefined
  /** Hide the arrow (when a neighbouring element already shows one). */
  noArrow?: boolean
  className?: string
}

const DIRECTION_CLASS = { up: 'text-up', down: 'text-down', flat: 'text-muted' } as const

/**
 * A gain or loss: arrow, signed figure and the user's up / down colour. The arrow and the sign carry the
 * meaning; colour only reinforces it.
 */
export function Change({ value, noArrow = false, className, ...options }: ChangeProps) {
  const parts = formatChange(value, options)
  return (
    <span className={cn('tnum inline-flex items-baseline gap-1 whitespace-nowrap', DIRECTION_CLASS[parts.direction], className)} data-direction={parts.direction}>
      {noArrow || parts.text === parts.full ? null : (
        <span aria-hidden="true" className="text-[0.7em]">
          {parts.arrow}
        </span>
      )}
      <span aria-hidden="true">{parts.text}</span>
      <span className="sr-only">{parts.spoken}</span>
    </span>
  )
}

export interface StatTileProps {
  label: ReactNode
  /** The headline figure, already formatted. */
  value: ReactNode
  /** A signed change beside the value: pass a `<Change />`. */
  delta?: ReactNode
  /** What the delta compares with: "today", "vs benchmark". */
  deltaLabel?: ReactNode
  /** A small trend, usually a `<Sparkline />`. */
  trend?: ReactNode
  hint?: ReactNode
  loading?: boolean
  className?: string
}

/** Type sizes of a headline figure in rem, from the usual one down to body text. */
const FIGURE_SIZES = [1.5, 1.25, 1.125, 1, 0.875, 0.75]

/** A figure on one line in the largest size that shows all of it; an amount is never cut off. */
function Figure({ children }: { children: ReactNode }) {
  const element = useRef<HTMLDivElement>(null)
  const fit = () => {
    const box = element.current
    if (!box) return
    for (const size of FIGURE_SIZES) {
      box.style.fontSize = `${size}rem`
      if (box.scrollWidth <= box.clientWidth) return
    }
  }
  useLayoutEffect(fit)
  useEffect(() => {
    const box = element.current
    if (!box) return
    const observer = new ResizeObserver(fit)
    observer.observe(box)
    return () => observer.disconnect()
  }, [])
  return (
    <div ref={element} className="min-w-0 flex-1 overflow-x-auto text-2xl leading-7 font-semibold whitespace-nowrap text-fg">
      {children}
    </div>
  )
}

/** A headline number: label, value, optional change and trend. Proportional figures, same sans as the rest. */
export function StatTile({ label, value, delta, deltaLabel, trend, hint, loading = false, className }: StatTileProps) {
  return (
    <div className={cn('flex min-w-0 flex-col gap-1 rounded-lg border border-line bg-surface p-4 shadow-sm', className)}>
      <div className="text-xs font-medium text-muted">{label}</div>
      {loading ? (
        <Skeleton className="h-7 w-28" />
      ) : (
        <div className="flex items-end justify-between gap-3">
          <Figure>{value}</Figure>
          {trend ? <div className="shrink-0">{trend}</div> : null}
        </div>
      )}
      {!loading && (delta || deltaLabel) ? (
        <div className="flex flex-wrap items-baseline gap-x-1.5 text-xs">
          {delta}
          {deltaLabel ? <span className="text-muted">{deltaLabel}</span> : null}
        </div>
      ) : null}
      {hint ? <div className="text-xs text-muted">{hint}</div> : null}
    </div>
  )
}

export function Skeleton({ className, ...rest }: HTMLAttributes<HTMLDivElement>) {
  return <div aria-hidden="true" className={cn('animate-pulse-soft rounded-sm bg-surface-3', className)} {...rest} />
}

/** A block of placeholder lines announced once as "Loading". */
export function SkeletonText({ lines = 3, className }: { lines?: number; className?: string }) {
  return (
    <div role="status" aria-label="Loading" className={cn('flex flex-col gap-2', className)}>
      {Array.from({ length: lines }, (_, index) => (
        <Skeleton key={index} className={cn('h-3.5', index === lines - 1 ? 'w-2/3' : 'w-full')} />
      ))}
    </div>
  )
}

export interface EmptyStateProps {
  title: ReactNode
  /** Says what to do next. */
  description?: ReactNode
  icon?: ReactNode
  /** A button or link that starts the next step. */
  action?: ReactNode
  compact?: boolean
  className?: string
}

export function EmptyState({ title, description, icon, action, compact = false, className }: EmptyStateProps) {
  return (
    <div className={cn('flex flex-col items-center justify-center text-center wrap-anywhere', compact ? 'gap-1.5 px-4 py-6' : 'gap-2 px-6 py-12', className)}>
      <div className="text-subtle">{icon ?? <InboxIcon size={compact ? 22 : 28} />}</div>
      <p className="text-sm font-medium text-fg">{title}</p>
      {description ? <p className="max-w-md text-sm text-muted">{description}</p> : null}
      {action ? <div className="mt-2 flex flex-wrap justify-center gap-2">{action}</div> : null}
    </div>
  )
}

export interface ErrorStateProps {
  /** Anything thrown; an `ApiError` shows the server's message, what it says about single fields, and its error code. */
  error: unknown
  /** What failed, in a few words: "Could not load orders". Without an answer to a change, that is said instead. */
  title?: ReactNode
  /** What may have happened and where to look, when a change got no answer and this page would not show it. */
  unsure?: string
  onRetry?: () => void
  retrying?: boolean
  compact?: boolean
  className?: string
}

/** Ref of a message that answers a press of a dialog's button: shows it when it appears below the part in view. */
export function revealInDialog(node: HTMLElement | null) {
  if (node?.closest('[role=dialog], [role=alertdialog]')) node.scrollIntoView({ block: 'nearest' })
}

/** So many remarks on single fields are listed. */
const SHOWN_REASONS = 6

export function ErrorState({ error, title = 'Something went wrong', unsure = NO_ANSWER.message, onRetry, retrying = false, compact = false, className }: ErrorStateProps) {
  const api = error instanceof ApiError ? error : null
  const message = api?.maybeDone ? unsure : (api?.message ?? (error instanceof Error && error.message ? error.message : 'An unexpected error occurred.'))
  const reasons = api?.fieldReasons ?? []
  return (
    <div ref={revealInDialog} role="alert" className={cn('flex flex-col items-center justify-center text-center wrap-anywhere', compact ? 'gap-1.5 px-4 py-6' : 'gap-2 px-6 py-12', className)}>
      <ErrorIcon size={compact ? 22 : 28} className="text-danger" />
      <p className="text-sm font-medium text-fg">{api?.maybeDone ? NO_ANSWER.title : title}</p>
      <p className="max-w-md text-sm text-muted">{message}</p>
      {reasons.length > 0 ? (
        <ul className="max-w-md text-sm text-fg">
          {reasons.slice(0, SHOWN_REASONS).map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
          {reasons.length > SHOWN_REASONS ? <li className="text-muted">and {reasons.length - SHOWN_REASONS} more</li> : null}
        </ul>
      ) : null}
      {api ? (
        <p className="text-xs text-subtle">
          Error code: <code className="font-mono">{api.code}</code>
          {api.status > 0 ? ` (HTTP ${api.status})` : null}
        </p>
      ) : null}
      {onRetry ? (
        <Button ref={keepPlace} className="mt-2" onClick={onRetry} loading={retrying} leftIcon={<RefreshIcon size={14} />}>
          Try again
        </Button>
      ) : null}
    </div>
  )
}

/**
 * An inline message box for forms and page sections. A screen reader speaks it whenever its text changes; with
 * `silent` it does not, for texts with figures that follow the prices.
 */
export function Callout({ tone = 'info', title, silent = false, children, className }: { tone?: Exclude<Tone, 'neutral' | 'accent'>; title?: ReactNode; silent?: boolean; children?: ReactNode; className?: string }) {
  const ToneIcon = TONE_ICONS[tone] ?? InfoIcon
  return (
    <div role={tone === 'danger' ? 'alert' : 'status'} aria-live={silent ? 'off' : undefined} className={cn('flex gap-2 rounded-md border px-3 py-2 text-sm', BADGE_TONES[tone], className)}>
      <ToneIcon size={16} className="mt-0.5" />
      <div className="min-w-0 text-fg">
        {title ? <p className="font-medium">{title}</p> : null}
        {children ? <div className={cn(title && 'mt-0.5', 'text-sm')}>{children}</div> : null}
      </div>
    </div>
  )
}

export interface KeyValueItem {
  label: ReactNode
  value: ReactNode
  /** Help text under the label. */
  hint?: ReactNode
}

export interface KeyValueListProps {
  items: readonly KeyValueItem[]
  /** `rows`: label left, value right. `stacked`: label above value. `grid`: stacked pairs in columns. */
  layout?: 'rows' | 'stacked' | 'grid'
  className?: string
}

export function KeyValueList({ items, layout = 'rows', className }: KeyValueListProps) {
  return (
    <dl className={cn(layout === 'grid' ? 'grid grid-cols-2 gap-x-6 gap-y-3 md:grid-cols-3' : layout === 'stacked' ? 'flex flex-col gap-3' : 'divide-y divide-line', className)}>
      {items.map((item, index) => (
        <div key={index} className={layout === 'rows' ? 'flex items-baseline justify-between gap-4 py-2 first:pt-0 last:pb-0' : 'min-w-0'}>
          <dt className={cn('text-xs text-muted', layout === 'rows' ? 'min-w-min' : 'min-w-0')}>
            {item.label}
            {item.hint ? <span className="block text-subtle">{item.hint}</span> : null}
          </dt>
          <dd className={cn('tnum text-sm text-fg', layout === 'rows' ? 'min-w-min text-right' : 'mt-0.5 min-w-0')}>{item.value}</dd>
        </div>
      ))}
    </dl>
  )
}

/** The dash of a figure that is not given. `reason` appears on hover and is read by screen readers. */
export function NotGiven({ reason }: { reason?: string | null }) {
  return (
    <span className="text-muted" title={reason ?? undefined}>
      <span aria-hidden={reason ? true : undefined}>—</span>
      {reason ? <span className="sr-only">{reason}</span> : null}
    </span>
  )
}

export interface TimeProps {
  value: DateInput
  /** `datetime` (default), `date`, or `relative` ("5 minutes ago"). */
  format?: 'datetime' | 'date' | 'relative'
  seconds?: boolean
  /** IANA zone of the exchange, shown on hover. */
  exchangeZone?: string
  /** Mark a world (simulated) time so it is never mistaken for wall-clock time. */
  world?: boolean
  className?: string
}

/** True where something else names the zone already: the header of a table column, for example. */
export const ZoneNamedContext = createContext(false)

const NO_BREAK = '\u00a0'

/** `Dec 17, 2026, 15:04` breaks between the date and the time, if it has to, and nowhere else. */
function dateAboveTime(text: string): string {
  const end = text.lastIndexOf(', ') + 1
  return `${text.slice(0, end).replaceAll(' ', NO_BREAK)} ${text.slice(end + 1)}`
}

/**
 * A point in time in the user's zone. When the exchange's clock shows another time, the zone is named behind it,
 * unless the surroundings do that. Hovering shows the same instant on the exchange's clock. World times carry a "sim"
 * tag and a dotted underline.
 */
export function Time({ value, format = 'datetime', seconds = false, exchangeZone, world = false, className }: TimeProps) {
  const { timeZone } = usePreferences()
  const zoneNamed = useContext(ZoneNamedContext)
  const date = toDate(value)
  if (!date) return <span className={cn('text-subtle', className)}>—</span>
  const dateOnly = typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)
  const text =
    format === 'relative' ? formatRelative(date) : format === 'date' || dateOnly ? formatDate(value, { timeZone }) : formatDateTime(date, { timeZone, seconds })
  const local = dateOnly ? '' : formatDateTime(date, { timeZone, seconds: true, zone: true })
  const exchange = formatInExchangeZone(value, exchangeZone)
  const zone = format !== 'datetime' || dateOnly || zoneNamed || isSameClock(timeZone, exchangeZone) ? '' : zoneAbbreviation(date, timeZone)
  const title = [world ? 'Simulated world time' : null, format === 'relative' ? local : null, exchange || null].filter(Boolean).join(' · ') || undefined
  return (
    <time dateTime={dateOnly ? (value as string) : date.toISOString()} title={title} className={cn('tnum', world && 'underline decoration-dotted underline-offset-2', className)}>
      {format === 'datetime' && !dateOnly ? dateAboveTime(text) : <span className="whitespace-nowrap">{text}</span>}
      {zone ? <span className="text-muted">{NO_BREAK}{zone}</span> : null}
      {world ? <wbr /> : null}
      {world ? <span className="ml-1 rounded-xs bg-warning-soft px-1 text-2xs font-medium text-warning no-underline">sim</span> : null}
    </time>
  )
}
