/**
 * Number formatting. Decimal strings from the API are formatted digit by digit, without passing through
 * binary floats, so "1234567890123.45" stays exact. Gains and losses always carry a sign and an arrow —
 * colour is an extra, never the only cue.
 */
import { abs, cmp, div, round, sign as signOf, stripZeros, toPlainString, tryDecimal, type Decimal, type DecimalInput } from './decimal'

/** Shown for missing or unparseable values. */
export const EMPTY = '\u2014'
/** A real minus sign, aligned with digits in tabular figures. */
export const MINUS = '\u2212'

export type SignDisplay = 'auto' | 'always' | 'never'
export type Direction = 'up' | 'down' | 'flat'

/** No mark for an unchanged figure: a dash in front of `$0.00` reads as a minus sign. */
export const ARROWS: Record<Direction, string> = { up: '\u25B2', down: '\u25BC', flat: '' }
export const DIRECTION_WORDS: Record<Direction, string> = { up: 'up', down: 'down', flat: 'unchanged' }

type Nullable<T> = T | null | undefined

function groupThousands(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
}

function signPrefix(direction: -1 | 0 | 1, display: SignDisplay): string {
  if (display === 'never') return ''
  if (direction < 0) return MINUS
  if (direction > 0 && display === 'always') return '+'
  return ''
}

export interface DecimalFormatOptions {
  /** Fewest decimals shown (zero padded). */
  minDecimals?: number
  /** Most decimals shown (rounded half away from zero). */
  maxDecimals?: number
  grouping?: boolean
  sign?: SignDisplay
}

/** Format the magnitude of a decimal: digits, grouping and decimals, no sign. */
function magnitude(value: Decimal, minDecimals: number, maxDecimals: number, grouping: boolean): string {
  let v = abs(value)
  if (v.scale > maxDecimals) v = round(v, maxDecimals)
  v = stripZeros(v, minDecimals)
  if (v.scale < minDecimals) v = round(v, minDecimals)
  const [whole = '0', fraction] = toPlainString(v).split('.')
  const head = grouping ? groupThousands(whole) : whole
  return fraction ? `${head}.${fraction}` : head
}

/**
 * An exact decimal with grouping: `formatDecimal('1234.5', { minDecimals: 2 })` → `1,234.50`.
 * Trailing zeros beyond `minDecimals` are dropped; digits beyond `maxDecimals` are rounded.
 */
export function formatDecimal(value: Nullable<DecimalInput>, options: DecimalFormatOptions = {}): string {
  const parsed = tryDecimal(value)
  if (!parsed) return EMPTY
  const { minDecimals = 0, grouping = true, sign = 'auto' } = options
  const maxDecimals = Math.max(options.maxDecimals ?? 8, minDecimals)
  const rounded = parsed.scale > maxDecimals ? round(parsed, maxDecimals) : parsed
  // A value that rounds to zero carries no sign: "-0.00" reads as a loss that is not there.
  return signPrefix(signOf(rounded), sign) + magnitude(rounded, minDecimals, maxDecimals, grouping)
}

const SYMBOLS: Record<string, string> = { USD: '$', EUR: '\u20AC', GBP: '\u00A3', JPY: '\u00A5', CNY: 'CN\u00A5', HKD: 'HK$', CAD: 'CA$', AUD: 'A$' }

export interface MoneyFormatOptions {
  currency?: string
  /** Decimals shown; money defaults to 2. */
  decimals?: number
  sign?: SignDisplay
  /** `1.2M` style for tiles and axes. */
  compact?: boolean
}

/** `formatMoney('-1250.5')` → `−$1,250.50`. Unknown currencies are suffixed: `1,250.50 CHF`. */
export function formatMoney(value: Nullable<DecimalInput>, options: MoneyFormatOptions = {}): string {
  const parsed = tryDecimal(value)
  if (!parsed) return EMPTY
  const { currency = 'USD', decimals = 2, sign = 'auto', compact = false } = options
  const rounded = round(parsed, decimals)
  const body = compact ? compactMagnitude(abs(parsed), 2) : magnitude(rounded, decimals, decimals, true)
  const direction = signOf(compact ? round(parsed, 2) : rounded)
  const symbol = SYMBOLS[currency.toUpperCase()]
  const prefix = signPrefix(direction, sign)
  return symbol ? `${prefix}${symbol}${body}` : `${prefix}${body} ${currency.toUpperCase()}`
}

/** Decimals that tell prices of this size apart: 2 from 1.00 up, 4 down to a cent, 8 below (coins). */
export function priceDecimals(price: DecimalInput): number {
  const size = abs(tryDecimal(price) ?? { int: 0n, scale: 0 })
  return cmp(size, '1') >= 0 || signOf(size) === 0 ? 2 : cmp(size, '0.01') >= 0 ? 4 : 8
}

/**
 * A price: 2 decimals, more for small prices when they have them (or as many as `decimals` says). `exact`
 * is for the price of an order: every decimal it was given with is shown.
 */
export function formatPrice(value: Nullable<DecimalInput>, options: { currency?: string | null; decimals?: number; exact?: boolean } = {}): string {
  const parsed = tryDecimal(value)
  if (!parsed) return EMPTY
  const decimals = options.decimals ?? Math.min(Math.max(stripZeros(parsed).scale, 2), options.exact ? 8 : priceDecimals(parsed))
  if (options.currency) return formatMoney(parsed, { currency: options.currency, decimals })
  return formatDecimal(parsed, { minDecimals: decimals, maxDecimals: decimals })
}

/** A quantity of shares or coins: trailing zeros removed, up to 8 decimals. */
export function formatQty(value: Nullable<DecimalInput>, options: { maxDecimals?: number; sign?: SignDisplay } = {}): string {
  return formatDecimal(value, { minDecimals: 0, maxDecimals: options.maxDecimals ?? 8, sign: options.sign })
}

export interface PercentFormatOptions {
  decimals?: number
  sign?: SignDisplay
  /** `ratio`: 0.0123 means 1.23% (default). `percent`: 1.23 means 1.23%. */
  scale?: 'ratio' | 'percent'
}

/** `formatPercent(0.0123)` → `1.23%`; `formatPercent(-0.5, { sign: 'always' })` → `−50.00%`. */
export function formatPercent(value: Nullable<DecimalInput>, options: PercentFormatOptions = {}): string {
  const parsed = tryDecimal(value)
  if (!parsed) return EMPTY
  const { decimals = 2, sign = 'auto', scale = 'ratio' } = options
  const percent = scale === 'ratio' ? { int: parsed.int * 100n, scale: parsed.scale } : parsed
  const rounded = round(percent, decimals)
  return `${signPrefix(signOf(rounded), sign)}${magnitude(rounded, decimals, decimals, true)}%`
}

const COMPACT_UNITS: ReadonlyArray<[suffix: string, zeros: number]> = [
  ['T', 12],
  ['B', 9],
  ['M', 6],
  ['K', 3],
]

function compactMagnitude(value: Decimal, decimals: number): string {
  for (const [suffix, zeros] of COMPACT_UNITS) {
    // Measured as the smaller unit would show it: 999,999 is not "1000K".
    const smaller = div(value, { int: 10n ** BigInt(zeros - 3), scale: 0 }, decimals)
    if (smaller && cmp(smaller, '1000') >= 0) {
      const scaled = div(value, { int: 10n ** BigInt(zeros), scale: 0 }, decimals)
      if (scaled) return `${toPlainString(stripZeros(scaled))}${suffix}`
    }
  }
  return toPlainString(stripZeros(round(value, decimals)))
}

/** `formatCompact(1234567)` → `1.23M`; values under 1,000 keep up to `decimals` decimals. */
export function formatCompact(value: Nullable<DecimalInput>, options: { decimals?: number; sign?: SignDisplay } = {}): string {
  const parsed = tryDecimal(value)
  if (!parsed) return EMPTY
  const { decimals = 2, sign = 'auto' } = options
  return signPrefix(signOf(round(parsed, decimals)), sign) + compactMagnitude(abs(parsed), decimals)
}

/** A plain JS number (market data, analytics) with fixed decimals and grouping. */
export function formatNumber(value: Nullable<number>, options: { decimals?: number; sign?: SignDisplay } = {}): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EMPTY
  const { decimals = 2, sign = 'auto' } = options
  return formatDecimal(value.toFixed(Math.min(decimals + 4, 20)), { minDecimals: decimals, maxDecimals: decimals, sign })
}

/** A count with its noun: "1 request", "1,204 requests"; `many` for nouns that take more than an "s". */
export function counted(value: number, one: string, many = `${one}s`): string {
  return `${formatNumber(value, { decimals: 0 })} ${value === 1 ? one : many}`
}

/** Which way a value points. Values that display as zero are flat. */
export function directionOf(value: Nullable<DecimalInput>, decimals?: number): Direction {
  const parsed = tryDecimal(value)
  if (!parsed) return 'flat'
  const direction = signOf(decimals === undefined ? parsed : round(parsed, decimals))
  return direction > 0 ? 'up' : direction < 0 ? 'down' : 'flat'
}

export interface ChangeParts {
  direction: Direction
  /** ▲, ▼ or – */
  arrow: string
  /** Signed figure: `+$12.50`, `−1.20%`. */
  text: string
  /** Arrow and figure together: `▲ +$12.50`. */
  full: string
  /** For screen readers: `up $12.50`. */
  spoken: string
}

export interface ChangeFormatOptions {
  kind?: 'money' | 'percent' | 'number' | 'quantity'
  currency?: string
  decimals?: number
  /** For `percent`: how the input is scaled. */
  scale?: 'ratio' | 'percent'
}

/**
 * A gain or loss with its sign and arrow. Use the `Change` component to render it; this function is for
 * tooltips, table exports and tests.
 */
export function formatChange(value: Nullable<DecimalInput>, options: ChangeFormatOptions = {}): ChangeParts {
  const { kind = 'number', currency, decimals, scale } = options
  const parsed = tryDecimal(value)
  if (!parsed) return { direction: 'flat', arrow: ARROWS.flat, text: EMPTY, full: EMPTY, spoken: 'no value' }
  let text: string
  let unsigned: string
  let effectiveDecimals: number | undefined
  if (kind === 'money') {
    effectiveDecimals = decimals ?? 2
    text = formatMoney(parsed, { currency, decimals: effectiveDecimals, sign: 'always' })
    unsigned = formatMoney(parsed, { currency, decimals: effectiveDecimals, sign: 'never' })
  } else if (kind === 'percent') {
    effectiveDecimals = decimals ?? 2
    text = formatPercent(parsed, { decimals: effectiveDecimals, sign: 'always', scale })
    unsigned = formatPercent(parsed, { decimals: effectiveDecimals, sign: 'never', scale })
  } else if (kind === 'quantity') {
    text = formatQty(parsed, { maxDecimals: decimals, sign: 'always' })
    unsigned = formatQty(parsed, { maxDecimals: decimals, sign: 'never' })
  } else {
    effectiveDecimals = decimals ?? 2
    text = formatDecimal(parsed, { minDecimals: effectiveDecimals, maxDecimals: effectiveDecimals, sign: 'always' })
    unsigned = formatDecimal(parsed, { minDecimals: effectiveDecimals, maxDecimals: effectiveDecimals, sign: 'never' })
  }
  const percentRatio = kind === 'percent' && (scale ?? 'ratio') === 'ratio'
  const direction = directionOf(percentRatio ? { int: parsed.int * 100n, scale: parsed.scale } : parsed, effectiveDecimals)
  const arrow = ARROWS[direction]
  return { direction, arrow, text, full: arrow ? `${arrow} ${text}` : text, spoken: `${DIRECTION_WORDS[direction]} ${unsigned}` }
}
