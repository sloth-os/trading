import { describe, expect, it } from 'vitest'

import { formatDate, formatDateTime, formatDuration, formatPeriod, formatRelative, instantFromLocal, localFromInstant, toIsoDate } from './datetime'
import { counted, EMPTY, formatChange, formatCompact, formatDecimal, formatMoney, formatPercent, formatPrice, formatQty } from './number'

const MINUS = '\u2212'

describe('decimal strings', () => {
  it('keeps every digit of values beyond double precision', () => {
    expect(formatMoney('1234567890123456789.12')).toBe('$1,234,567,890,123,456,789.12')
    expect(formatQty('0.123456789012345678', { maxDecimals: 18 })).toBe('0.123456789012345678')
    expect(formatDecimal('9007199254740993')).toBe('9,007,199,254,740,993')
  })

  it('rounds half up on the decimal digits, not on a binary float', () => {
    expect(formatMoney('1.005')).toBe('$1.01')
    expect(formatMoney('2.675')).toBe('$2.68')
    expect(formatMoney('0.125', { decimals: 2 })).toBe('$0.13')
    expect(formatPercent('0.123456')).toBe('12.35%')
    expect(formatPercent('1.005', { scale: 'percent' })).toBe('1.01%')
  })

  it('formats money with sign, symbol and grouping', () => {
    expect(formatMoney('-1250.5')).toBe(`${MINUS}$1,250.50`)
    expect(formatMoney('1250.5', { sign: 'always' })).toBe('+$1,250.50')
    expect(formatMoney('1250.5', { currency: 'CHF' })).toBe('1,250.50 CHF')
    expect(formatMoney('1234567.891', { compact: true })).toBe('$1.23M')
  })

  it('never shows a signed zero', () => {
    expect(formatMoney('-0.004')).toBe('$0.00')
    expect(formatPercent('-0.00001', { sign: 'always' })).toBe('0.00%')
    expect(formatChange('-0.004', { kind: 'money' }).direction).toBe('flat')
  })

  it('formats quantities without trailing zeros and prices with enough decimals', () => {
    expect(formatQty('10.5000')).toBe('10.5')
    expect(formatQty('0.00000001')).toBe('0.00000001')
    expect(formatQty('1500')).toBe('1,500')
    expect(formatPrice('187.5')).toBe('187.50')
    expect(formatPrice('0.0425')).toBe('0.0425')
    // Coins trade far below a cent: four decimals would show a price of zero.
    expect(formatPrice('0.00001234')).toBe('0.00001234')
    expect(formatPrice(0.0000095)).toBe('0.0000095')
    // The price of an order is stated as it was given, not rounded to cents.
    expect(formatPrice('187.1255', { exact: true })).toBe('187.1255')
    expect(formatPrice('187.5000', { exact: true, currency: 'USD' })).toBe('$187.50')
  })

  it('formats compact numbers', () => {
    expect(formatCompact('1234567')).toBe('1.23M')
    expect(formatCompact('999')).toBe('999')
    expect(formatCompact('-2500000000')).toBe(`${MINUS}2.5B`)
    // Rounding up to a thousand moves to the next unit.
    expect(formatCompact('999999')).toBe('1M')
    expect(formatCompact('999.999')).toBe('1K')
    expect(formatCompact('-999999999')).toBe(`${MINUS}1B`)
    // A value that shows as zero has no sign.
    expect(formatCompact('-0.001')).toBe('0')
    expect(formatMoney('-0.001', { compact: true })).toBe('$0')
  })

  it('shows a dash for missing or malformed values', () => {
    expect(formatMoney(null)).toBe(EMPTY)
    expect(formatQty('abc')).toBe(EMPTY)
    expect(formatPercent(undefined)).toBe(EMPTY)
  })
})

it('writes a count with its noun', () => {
  expect([0, 1, 1204].map((value) => counted(value, 'request'))).toEqual(['0 requests', '1 request', '1,204 requests'])
  expect(counted(2, 'repetition is', 'repetitions are')).toBe('2 repetitions are')
})

describe('gains and losses', () => {
  it('carry a sign, an arrow and spoken words', () => {
    const gain = formatChange('12.5', { kind: 'money' })
    expect(gain).toMatchObject({ direction: 'up', arrow: '\u25B2', text: '+$12.50', full: '\u25B2 +$12.50', spoken: 'up $12.50' })
    const loss = formatChange('-0.012', { kind: 'percent' })
    expect(loss).toMatchObject({ direction: 'down', arrow: '\u25BC', text: `${MINUS}1.20%`, spoken: 'down 1.20%' })
    // An unchanged figure has no mark: a dash would read as a minus sign.
    expect(formatChange('0', { kind: 'money' })).toMatchObject({ direction: 'flat', arrow: '', text: '$0.00', full: '$0.00', spoken: 'unchanged $0.00' })
  })
})

describe('dates and durations', () => {
  it('shows an instant in the requested zone', () => {
    const instant = '2026-03-09T01:30:00Z'
    expect(formatDateTime(instant, { timeZone: 'America/New_York' })).toContain('Mar 8, 2026')
    expect(formatDateTime(instant, { timeZone: 'Asia/Tokyo' })).toContain('Mar 9, 2026')
    expect(toIsoDate(instant, 'America/New_York')).toBe('2026-03-08')
    expect(toIsoDate(instant, 'Asia/Tokyo')).toBe('2026-03-09')
  })

  it('keeps a calendar date on its day in every zone', () => {
    expect(formatDate('2026-03-09', { timeZone: 'America/Los_Angeles' })).toBe('Mar 9, 2026')
    expect(formatPeriod('2020-01-02', '2023-12-29')).toBe('Jan 2, 2020 to Dec 29, 2023')
  })

  it('formats durations and relative times', () => {
    expect(formatDuration(850)).toBe('850 ms')
    expect(formatDuration(42_000)).toBe('42s')
    expect(formatDuration(185_000)).toBe('3m 05s')
    expect(formatDuration(2 * 3600_000 + 7 * 60_000)).toBe('2h 07m')
    expect(formatDuration(null)).toBe(EMPTY)
    expect(formatRelative('2026-03-09T01:00:00Z', '2026-03-09T01:05:00Z')).toBe('5 minutes ago')
  })
})

describe('a date and time field', () => {
  const zone = 'America/New_York'
  it('reads and writes the clocks of a zone', () => {
    expect(instantFromLocal('2026-01-05T09:30', zone)).toBe('2026-01-05T14:30:00.000Z')
    expect(instantFromLocal('2026-07-06T09:30', zone)).toBe('2026-07-06T13:30:00.000Z')
    expect(localFromInstant('2026-07-06T13:30:00Z', zone)).toBe('2026-07-06T09:30')
    expect(instantFromLocal('2026-07-06T09:30', 'UTC')).toBe('2026-07-06T09:30:00.000Z')
    expect(instantFromLocal('', zone)).toBeNull()
    expect(instantFromLocal('2026-13-40T99:00', zone)).toBeNull()
  })
  it('survives the days on which the clocks change', () => {
    expect(instantFromLocal('2026-03-08T01:30', zone)).toBe('2026-03-08T06:30:00.000Z')
    expect(instantFromLocal('2026-03-08T03:30', zone)).toBe('2026-03-08T07:30:00.000Z')
    // 02:30 does not exist that day, and 01:30 exists twice in November: the first one counts.
    expect(instantFromLocal('2026-03-08T02:30', zone)).toBe('2026-03-08T07:30:00.000Z')
    expect(instantFromLocal('2026-11-01T01:30', zone)).toBe('2026-11-01T05:30:00.000Z')
    expect(instantFromLocal('2026-11-01T12:00', zone)).toBe('2026-11-01T17:00:00.000Z')
  })
})
