import { useCallback, type KeyboardEvent } from 'react'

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

/** Keep only what can become a valid decimal while typing: digits, one point, an optional leading minus. */
export function sanitizeDecimalText(text: string, maxDecimals = 8, allowNegative = false): string {
  let out = ''
  let seenPoint = false
  let decimals = 0
  for (const ch of text.replace(/[,\s_]/g, '').replace(/\u2212/g, '-')) {
    if (ch >= '0' && ch <= '9') {
      if (seenPoint) {
        if (decimals >= maxDecimals) continue
        decimals += 1
      }
      out += ch
    } else if (ch === '.' && !seenPoint && maxDecimals > 0) {
      seenPoint = true
      out += ch
    } else if (ch === '-' && allowNegative && out === '') {
      out += ch
    }
  }
  return out
}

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
      value={value}
      onChange={(event) => onValueChange(sanitizeDecimalText(event.target.value, maxDecimals, allowNegative))}
      onBlur={(event) => {
        const tidy = normalizeDecimalText(value, min, max)
        if (tidy !== value) onValueChange(tidy)
        onBlur?.(event)
      }}
      onKeyDown={handleKeyDown}
    />
  )
}
