import { useCallback, useState, type KeyboardEvent } from 'react'

import { add, cmp, sub, toPlainString, tryDecimal } from '@/lib/format/decimal'

import { Input, type InputProps } from './Input'

export interface NumberInputProps extends Omit<InputProps, 'value' | 'onChange' | 'type' | 'inputMode' | 'min' | 'max' | 'step'> {
  /** A decimal string such as `"12.50"`; empty when nothing is entered. Never a float. */
  value: string
  onValueChange: (value: string) => void
  /** Most digits after the decimal point (0 for whole numbers). */
  maxDecimals?: number
  allowNegative?: boolean
  /** Bounds as decimal strings; applied when the field loses focus and when stepping. */
  min?: string
  max?: string
  /** Amount added or removed with the arrow keys. */
  step?: string
}

/** "1,000" is a thousand. In "0,500" and "1234,567", which nobody writes for groups of digits, the comma starts the fraction. */
const THOUSAND = /^[1-9]\d{0,2},\d{3}$/
/** "1,234", "12,34,567", "1.000.000". */
const GROUPS = /^[1-9]\d*(?:(?:,\d{2,3})*,\d{3}|(?:\.\d{3})+)$/

/** The place of the decimal separator in digits with points and commas, or -1. */
function decimalPlace(digits: string): number {
  const first = digits.search(/[.,]/)
  const last = digits.search(/[.,]\d*$/)
  if (first === last) return THOUSAND.test(digits) ? -1 : first
  // After groups the other mark starts the fraction: "1.000,50", "1,234.50".
  const other = digits.search(digits[first] === ',' ? /\./ : /,/)
  if (other > first) return GROUPS.test(digits.slice(0, other)) ? other : first
  // Several of one kind divide groups, except a point that was only typed twice: "1..5".
  return digits[first] === ',' || GROUPS.test(digits) ? -1 : first
}

/** The characters of a typed text that can belong to a number: digits, points, commas and a leading minus. */
function numberCharacters(text: string, allowNegative: boolean): string {
  const written = text.replace(/\u2212/g, '-').replace(allowNegative ? /[^\d.,-]/g : /[^\d.,]/g, '')
  return written.replace(/(.)-+/g, '$1').replace(/,,+/g, ',')
}

/**
 * What a typed text means: digits, at most one point before the decimals, an optional leading minus. A comma is read
 * as the decimal separator too, unless it divides groups of digits: "0,5" is 0.5, "1,000" is 1000.
 */
export function sanitizeDecimalText(text: string, maxDecimals = 8, allowNegative = false): string {
  const [, minus = '', digits = ''] = /^(-?)(.*)$/.exec(numberCharacters(text, allowNegative)) ?? []
  const place = decimalPlace(digits)
  const whole = (place < 0 ? digits : digits.slice(0, place)).replace(/\D/g, '')
  const fraction = place < 0 || maxDecimals === 0 ? '' : `.${digits.slice(place + 1).replace(/\D/g, '').slice(0, maxDecimals)}`
  return `${minus}${whole}${fraction}`
}

/** Texts that the next digits can turn into another number: "1,00" into "1,000", "1.000" into "1.000,50". */
const UNFINISHED = /,|\..*\.|^-?[1-9]\d{0,2}\.\d{3}$/

/** Tidy a typed value on blur: `"007.50"` → `"7.50"`, `"5."` → `"5"`, `"."` → `""`; then clamp to the bounds. */
export function normalizeDecimalText(text: string, min?: string, max?: string): string {
  const parsed = tryDecimal(text)
  if (!parsed) return ''
  let value = toPlainString(parsed)
  if (min !== undefined && cmp(value, min) < 0) value = toPlainString(tryDecimal(min) ?? parsed)
  if (max !== undefined && cmp(value, max) > 0) value = toPlainString(tryDecimal(max) ?? parsed)
  return value
}

/**
 * A text field for exact decimals (prices, quantities, cash). The value is a string end to end, so nothing is
 * lost to binary floating point. Arrow keys step by `step`.
 */
export function NumberInput({ value, onValueChange, maxDecimals = 8, allowNegative = false, min, max, step, onBlur, onKeyDown, ...rest }: NumberInputProps) {
  // An unfinished text stays as it is typed. When the field is left or Enter is pressed, it shows what is used.
  const [draft, setDraft] = useState('')
  const shown = draft && sanitizeDecimalText(draft, maxDecimals, allowNegative) === value ? draft : value
  const stepBy = useCallback(
    (direction: 1 | -1) => {
      if (!step) return
      const current = tryDecimal(value) ?? tryDecimal('0')
      if (!current) return
      const next = toPlainString(direction > 0 ? add(current, step) : sub(current, step))
      const floor = min ?? (allowNegative ? undefined : '0')
      onValueChange(normalizeDecimalText(next, floor, max))
    },
    [step, value, min, max, allowNegative, onValueChange],
  )

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') setDraft('')
    onKeyDown?.(event)
    if (event.defaultPrevented || !step) return
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      stepBy(1)
    } else if (event.key === 'ArrowDown') {
      event.preventDefault()
      stepBy(-1)
    }
  }

  return (
    <Input
      {...rest}
      type="text"
      inputMode={allowNegative ? 'text' : 'decimal'}
      autoComplete="off"
      numeric
      value={shown}
      onChange={(event) => {
        const written = numberCharacters(event.target.value, allowNegative)
        // A point stays also where only whole numbers are used: without it the digits behind it would join those before.
        setDraft(UNFINISHED.test(written) || (maxDecimals === 0 && written.includes('.')) ? written : '')
        onValueChange(sanitizeDecimalText(written, maxDecimals, allowNegative))
      }}
      onBlur={(event) => {
        setDraft('')
        const tidy = normalizeDecimalText(value, min, max)
        if (tidy !== value) onValueChange(tidy)
        onBlur?.(event)
      }}
      onKeyDown={handleKeyDown}
    />
  )
}
