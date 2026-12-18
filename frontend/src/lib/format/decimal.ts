/**
 * A small exact decimal for DISPLAY maths only (totals in a preview, a percentage of two amounts).
 * The ledger lives on the server: never compute balances here and send them back.
 *
 * Values are an unscaled BigInt and a scale: 12.50 is { int: 1250n, scale: 2 }. Nothing passes through
 * binary floating point unless `toNumber` is called explicitly.
 */
export interface Decimal {
  readonly int: bigint
  readonly scale: number
}

export type DecimalInput = string | number | bigint | Decimal
export type Rounding = 'half-up' | 'half-even' | 'down'

const DECIMAL_RE = /^([+-])?(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/

function isDecimal(value: unknown): value is Decimal {
  return typeof value === 'object' && value !== null && typeof (value as Decimal).int === 'bigint'
}

function pow10(n: number): bigint {
  return 10n ** BigInt(n)
}

/** Parse a decimal string (or number / bigint). Returns null when the text is not a finite decimal. */
export function tryDecimal(value: DecimalInput | null | undefined): Decimal | null {
  if (value === null || value === undefined) return null
  if (isDecimal(value)) return value
  if (typeof value === 'bigint') return { int: value, scale: 0 }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return null
    return tryDecimal(String(value))
  }
  const text = value.trim().replace(/[,_\s]/g, '').replace(/^\u2212/, '-')
  const match = DECIMAL_RE.exec(text)
  if (!match) return null
  const [, sign, whole = '', fraction = '', exponent] = match
  if (whole === '' && fraction === '') return null
  let int = BigInt(whole + fraction || '0')
  let scale = fraction.length
  if (exponent) scale -= Number(exponent)
  if (scale < 0) {
    int *= pow10(-scale)
    scale = 0
  }
  if (scale > 1000) return null
  if (sign === '-') int = -int
  return { int, scale }
}

/** Parse or throw. Use `tryDecimal` for untrusted text. */
export function decimal(value: DecimalInput): Decimal {
  const parsed = tryDecimal(value)
  if (!parsed) throw new RangeError(`not a decimal: ${String(value)}`)
  return parsed
}

function align(a: Decimal, b: Decimal): [bigint, bigint, number] {
  if (a.scale === b.scale) return [a.int, b.int, a.scale]
  if (a.scale > b.scale) return [a.int, b.int * pow10(a.scale - b.scale), a.scale]
  return [a.int * pow10(b.scale - a.scale), b.int, b.scale]
}

export function add(a: DecimalInput, b: DecimalInput): Decimal {
  const [x, y, scale] = align(decimal(a), decimal(b))
  return { int: x + y, scale }
}

export function sub(a: DecimalInput, b: DecimalInput): Decimal {
  const [x, y, scale] = align(decimal(a), decimal(b))
  return { int: x - y, scale }
}

export function mul(a: DecimalInput, b: DecimalInput): Decimal {
  const x = decimal(a)
  const y = decimal(b)
  return { int: x.int * y.int, scale: x.scale + y.scale }
}

function divideRounded(numerator: bigint, denominator: bigint, rounding: Rounding): bigint {
  const negative = numerator < 0n !== denominator < 0n
  const n = numerator < 0n ? -numerator : numerator
  const d = denominator < 0n ? -denominator : denominator
  let quotient = n / d
  const remainder = n % d
  if (rounding !== 'down' && remainder !== 0n) {
    const twice = remainder * 2n
    if (twice > d || (twice === d && (rounding === 'half-up' || quotient % 2n === 1n))) quotient += 1n
  }
  return negative ? -quotient : quotient
}

/** a / b rounded to `scale` decimals. Division by zero returns null. */
export function div(a: DecimalInput, b: DecimalInput, scale = 8, rounding: Rounding = 'half-up'): Decimal | null {
  const x = decimal(a)
  const y = decimal(b)
  if (y.int === 0n) return null
  // (x.int / 10^xs) / (y.int / 10^ys) = x.int * 10^(ys + scale) / (y.int * 10^xs) at the target scale
  const numerator = x.int * pow10(y.scale + scale)
  const denominator = y.int * pow10(x.scale)
  return { int: divideRounded(numerator, denominator, rounding), scale }
}

export function neg(a: DecimalInput): Decimal {
  const x = decimal(a)
  return { int: -x.int, scale: x.scale }
}

export function abs(a: DecimalInput): Decimal {
  const x = decimal(a)
  return x.int < 0n ? { int: -x.int, scale: x.scale } : x
}

/** -1, 0 or 1. */
export function sign(a: DecimalInput): -1 | 0 | 1 {
  const x = decimal(a)
  return x.int === 0n ? 0 : x.int < 0n ? -1 : 1
}

export function isZero(a: DecimalInput): boolean {
  return decimal(a).int === 0n
}

/** -1 when a < b, 0 when equal, 1 when a > b. */
export function cmp(a: DecimalInput, b: DecimalInput): -1 | 0 | 1 {
  const [x, y] = align(decimal(a), decimal(b))
  return x === y ? 0 : x < y ? -1 : 1
}

/** Round to `scale` decimals (ties away from zero by default). The result has exactly that scale. */
export function round(a: DecimalInput, scale: number, rounding: Rounding = 'half-up'): Decimal {
  const x = decimal(a)
  if (x.scale === scale) return x
  if (x.scale < scale) return { int: x.int * pow10(scale - x.scale), scale }
  return { int: divideRounded(x.int, pow10(x.scale - scale), rounding), scale }
}

/** Plain digits: `-1234.50`. Keeps the scale; no grouping. */
export function toPlainString(a: DecimalInput): string {
  const x = decimal(a)
  const negative = x.int < 0n
  const digits = (negative ? -x.int : x.int).toString()
  if (x.scale === 0) return (negative ? '-' : '') + digits
  const padded = digits.padStart(x.scale + 1, '0')
  const whole = padded.slice(0, padded.length - x.scale)
  const fraction = padded.slice(padded.length - x.scale)
  return `${negative ? '-' : ''}${whole}.${fraction}`
}

/** Round and print with exactly `scale` decimals. */
export function toFixed(a: DecimalInput, scale: number, rounding: Rounding = 'half-up'): string {
  return toPlainString(round(a, scale, rounding))
}

/** Remove trailing fractional zeros, keeping at least `minScale` decimals. */
export function stripZeros(a: DecimalInput, minScale = 0): Decimal {
  let { int, scale } = decimal(a)
  while (scale > minScale && int % 10n === 0n) {
    int /= 10n
    scale -= 1
  }
  return { int, scale }
}

/** Approximate conversion for charts and sorting. Never for money that is shown as a figure. */
export function toNumber(a: DecimalInput): number {
  return Number(toPlainString(a))
}

/** True when the text is a well-formed decimal (optionally limited to `maxScale` decimals). */
export function isDecimalString(value: string, options: { maxScale?: number; allowNegative?: boolean } = {}): boolean {
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(value.trim())) return false
  const parsed = tryDecimal(value)
  if (!parsed) return false
  if (options.allowNegative === false && parsed.int < 0n) return false
  if (options.maxScale !== undefined && stripZeros(parsed).scale > options.maxScale) return false
  return true
}
