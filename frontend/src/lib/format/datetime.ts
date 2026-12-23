/**
 * Dates and times. Instants from the API are ISO 8601 UTC; they are shown in the user's time zone, with the
 * exchange's zone available on hover (see the `Time` component). Calendar dates (`YYYY-MM-DD`) have no zone
 * and are never shifted.
 */
import { EMPTY } from './number'

export type DateInput = string | number | Date | null | undefined

export const DEFAULT_EXCHANGE_ZONE = 'America/New_York'
const LOCALE = 'en-US'
const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/

const cache = new Map<string, Intl.DateTimeFormat>()

function formatter(options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = JSON.stringify(options)
  let found = cache.get(key)
  if (!found) {
    try {
      found = new Intl.DateTimeFormat(LOCALE, options)
    } catch {
      // An unknown time zone name: fall back to the browser's zone instead of failing the render.
      const { timeZone: _ignored, ...rest } = options
      found = new Intl.DateTimeFormat(LOCALE, rest)
    }
    cache.set(key, found)
  }
  return found
}

/** The browser's IANA zone, e.g. `Europe/Berlin`. */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

/** The zone to display in: the user's preference, or the browser's when it is empty. */
export function resolveTimeZone(preference?: string | null): string {
  return preference && isValidTimeZone(preference) ? preference : browserTimeZone()
}

export function isValidTimeZone(zone: string): boolean {
  try {
    new Intl.DateTimeFormat(LOCALE, { timeZone: zone })
    return true
  } catch {
    return false
  }
}

/** Zones offered in the settings form (the browser's list when available). */
export function listTimeZones(): string[] {
  const intl = Intl as typeof Intl & { supportedValuesOf?: (key: string) => string[] }
  try {
    const zones = intl.supportedValuesOf?.('timeZone')
    if (zones && zones.length > 0) return zones.includes('UTC') ? zones : ['UTC', ...zones]
  } catch {
    // fall through to the short list
  }
  return ['UTC', 'America/New_York', 'America/Chicago', 'America/Los_Angeles', 'Europe/London', 'Europe/Berlin', 'Asia/Shanghai', 'Asia/Hong_Kong', 'Asia/Tokyo', 'Australia/Sydney']
}

export function toDate(value: DateInput): Date | null {
  if (value === null || value === undefined || value === '') return null
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value
  if (typeof value === 'number') {
    // Epoch seconds (market data keys) or milliseconds.
    const date = new Date(Math.abs(value) < 1e11 ? value * 1000 : value)
    return Number.isNaN(date.getTime()) ? null : date
  }
  const dateOnly = DATE_ONLY.exec(value)
  const date = dateOnly ? new Date(Date.UTC(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]))) : new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

function isDateOnly(value: DateInput): boolean {
  return typeof value === 'string' && DATE_ONLY.test(value)
}

export interface DateTimeOptions {
  timeZone?: string | null
  seconds?: boolean
  /** Append the short zone name: `15:04 EST`. */
  zone?: boolean
}

/** `Dec 17, 2026, 15:04` in the given zone. */
export function formatDateTime(value: DateInput, options: DateTimeOptions = {}): string {
  const date = toDate(value)
  if (!date) return EMPTY
  if (isDateOnly(value)) return formatDate(value)
  return formatter({
    timeZone: options.timeZone ?? undefined,
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: options.seconds ? '2-digit' : undefined,
    hourCycle: 'h23',
    timeZoneName: options.zone ? 'short' : undefined,
  }).format(date)
}

/** `Dec 17, 2026`. A calendar date (`YYYY-MM-DD`) is printed as is, whatever the zone. */
export function formatDate(value: DateInput, options: { timeZone?: string | null; weekday?: boolean } = {}): string {
  const date = toDate(value)
  if (!date) return EMPTY
  return formatter({
    timeZone: isDateOnly(value) ? 'UTC' : (options.timeZone ?? undefined),
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    weekday: options.weekday ? 'short' : undefined,
  }).format(date)
}

/** `Jan 2, 2020 to Dec 29, 2023`: the first and the last day of a period. */
export function formatPeriod(first: DateInput, last: DateInput): string {
  return `${formatDate(first)} to ${formatDate(last)}`
}

/** `15:04` (or `15:04:05`). */
export function formatTime(value: DateInput, options: DateTimeOptions = {}): string {
  const date = toDate(value)
  if (!date) return EMPTY
  return formatter({
    timeZone: options.timeZone ?? undefined,
    hour: '2-digit',
    minute: '2-digit',
    second: options.seconds ? '2-digit' : undefined,
    hourCycle: 'h23',
    timeZoneName: options.zone ? 'short' : undefined,
  }).format(date)
}

/** `YYYY-MM-DD` of an instant in a zone (for date inputs and table exports). */
export function toIsoDate(value: DateInput, timeZone?: string | null): string {
  const date = toDate(value)
  if (!date) return ''
  if (isDateOnly(value)) return value as string
  const parts = formatter({ timeZone: timeZone ?? undefined, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(date)
  const pick = (type: string) => parts.find((part) => part.type === type)?.value ?? ''
  return `${pick('year')}-${pick('month')}-${pick('day')}`
}

/** An instant as the text of a date and time field (`YYYY-MM-DDTHH:MM`) on the clocks of a zone. */
export function localFromInstant(value: DateInput, timeZone?: string | null): string {
  const date = toDate(value)
  return date ? `${toIsoDate(date, timeZone)}T${formatTime(date, { timeZone })}` : ''
}

/**
 * The instant at which the clocks of a zone show the text of a date and time field, as ISO 8601 UTC; `null` when
 * the text is not a date and time. An hour that the clocks skip counts from before the change.
 */
export function instantFromLocal(local: string, timeZone?: string | null): string | null {
  const wall = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(local) ? Date.parse(`${local}:00Z`) : NaN
  if (Number.isNaN(wall)) return null
  const offsetAt = (instant: number) => Date.parse(`${localFromInstant(new Date(instant), timeZone)}:00Z`) - instant
  // The offset a day earlier and a day later are the only two the clocks can have around this time.
  const [before, after] = [wall - offsetAt(wall - 86_400_000), wall - offsetAt(wall + 86_400_000)]
  const exact = [before, after].find((instant) => localFromInstant(new Date(instant), timeZone) === local)
  return new Date(exact ?? before).toISOString()
}

/** The short name of a zone at an instant: `GMT+1`, `EST`. */
export function zoneAbbreviation(value: DateInput, timeZone?: string | null): string {
  const date = toDate(value)
  if (!date) return ''
  return formatter({ timeZone: timeZone ?? undefined, timeZoneName: 'short' }).formatToParts(date).find((part) => part.type === 'timeZoneName')?.value ?? ''
}

/** A zone in words, the same in summer and winter: `Berlin time`, `UTC`. */
export function zoneLabel(timeZone: string): string {
  const [area, ...place] = timeZone.split('/')
  const city = place.at(-1)
  return !city || area === 'Etc' ? (city ?? timeZone) : `${city.replace(/_/g, ' ')} time`
}

const sameClocks = new Map<string, boolean>()

/** Whether the clocks of two zones show the same all year: a time then needs no word about its zone. */
export function isSameClock(timeZone: string, exchangeZone: string = DEFAULT_EXCHANGE_ZONE): boolean {
  const key = `${timeZone} ${exchangeZone}`
  let same = sameClocks.get(key)
  if (same === undefined) {
    const year = new Date().getUTCFullYear()
    same = Array.from({ length: 12 }, (_, month) => new Date(Date.UTC(year, month, 15))).every((date) => localFromInstant(date, timeZone) === localFromInstant(date, exchangeZone))
    sameClocks.set(key, same)
  }
  return same
}

/** The label for the hover title: the same instant on the exchange's clock. */
export function formatInExchangeZone(value: DateInput, exchangeZone: string = DEFAULT_EXCHANGE_ZONE): string {
  const date = toDate(value)
  if (!date || isDateOnly(value)) return ''
  return `${formatDateTime(date, { timeZone: exchangeZone, zone: true })} (${zoneLabel(exchangeZone)})`
}

const RELATIVE_STEPS: ReadonlyArray<[unit: Intl.RelativeTimeFormatUnit, seconds: number]> = [
  ['year', 365 * 86400],
  ['month', 30 * 86400],
  ['week', 7 * 86400],
  ['day', 86400],
  ['hour', 3600],
  ['minute', 60],
]
let relativeFormat: Intl.RelativeTimeFormat | null = null

/** `5 minutes ago`, `in 2 hours`, `just now`. */
export function formatRelative(value: DateInput, now: DateInput = new Date()): string {
  const date = toDate(value)
  const base = toDate(now)
  if (!date || !base) return EMPTY
  const seconds = Math.round((date.getTime() - base.getTime()) / 1000)
  if (Math.abs(seconds) < 45) return 'just now'
  relativeFormat ??= new Intl.RelativeTimeFormat(LOCALE, { numeric: 'auto' })
  for (const [unit, size] of RELATIVE_STEPS) {
    if (Math.abs(seconds) >= size) return relativeFormat.format(Math.round(seconds / size), unit)
  }
  return relativeFormat.format(Math.round(seconds / 60), 'minute')
}

/** A length of time from milliseconds: `850 ms`, `42s`, `3m 05s`, `2h 07m`, `3d 4h`. */
export function formatDuration(milliseconds: number | null | undefined): string {
  if (milliseconds === null || milliseconds === undefined || !Number.isFinite(milliseconds)) return EMPTY
  const ms = Math.abs(milliseconds)
  if (ms < 1000) return `${Math.round(ms)} ms`
  const total = Math.round(ms / 1000)
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  const two = (n: number) => String(n).padStart(2, '0')
  if (days > 0) return `${days}d ${hours}h`
  if (hours > 0) return `${hours}h ${two(minutes)}m`
  if (minutes > 0) return `${minutes}m ${two(seconds)}s`
  return `${seconds}s`
}
