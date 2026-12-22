import type { Time, UTCTimestamp } from 'lightweight-charts'

import { formatDate, formatDateTime, formatTime, isSameClock, toIsoDate } from '@/lib/format/datetime'

/** Epoch seconds (UTC) or a calendar date `YYYY-MM-DD`. */
export type ChartTime = number | string

export function toChartTime(time: ChartTime): Time {
  return typeof time === 'number' ? (time as UTCTimestamp) : time
}

/** Seconds since the epoch for ordering and range maths. */
export function timeToSeconds(time: ChartTime | Time): number {
  if (typeof time === 'number') return time
  if (typeof time === 'string') return Math.floor(Date.parse(time.length === 10 ? `${time}T00:00:00Z` : time) / 1000)
  return Math.floor(Date.UTC(time.year, time.month - 1, time.day) / 1000)
}

/** Daily data is keyed by calendar date or by midnight UTC: show dates, never clock times. */
export function isDailySeries(times: readonly ChartTime[]): boolean {
  return times.every((time) => typeof time === 'string' || time % 86400 === 0)
}

export function formatChartTime(time: ChartTime | Time, daily: boolean, timeZone: string): string {
  const seconds = timeToSeconds(time)
  if (!Number.isFinite(seconds)) return ''
  if (daily) return formatDate(toIsoDate(seconds * 1000, 'UTC'))
  return formatDateTime(seconds * 1000, { timeZone, zone: !isSameClock(timeZone) })
}

/**
 * Axis tick labels; null leaves the label to the library (years and months). A day is named with its month: the
 * library fills gaps between months with single days, and a lone "19" beside "Oct" and "2024" says nothing.
 * Dates of daily data are UTC, everything else is in the user's zone (the library's own labels are always UTC).
 */
export function tickLabel(time: Time, tickType: number, daily: boolean, timeZone: string): string | null {
  const ms = timeToSeconds(time) * 1000
  if (tickType === 2) return formatDate(daily ? toIsoDate(ms, 'UTC') : ms, { timeZone }).replace(/,? \d{4}$/, '')
  if (tickType >= 3 && !daily) return formatTime(ms, { timeZone, seconds: tickType === 4 })
  return null
}

/** Ascending, one point per time: what the chart library requires. */
export function sortedUnique<T extends { time: ChartTime }>(points: readonly T[]): T[] {
  let ordered = true
  for (let i = 1; i < points.length; i += 1) {
    if (timeToSeconds((points[i] as T).time) <= timeToSeconds((points[i - 1] as T).time)) {
      ordered = false
      break
    }
  }
  if (ordered) return points as T[]
  const byTime = new Map<number, T>()
  for (const point of points) byTime.set(timeToSeconds(point.time), point)
  return [...byTime.entries()].sort((a, b) => a[0] - b[0]).map((entry) => entry[1])
}

let canvasSupport: boolean | null = null

/**
 * Whether this environment can draw on a 2D canvas. Without it (very old browsers, locked-down embeds, test
 * DOMs) the chart library fails later, inside its own render loop, so the charts check first and show their
 * table view instead.
 */
export function canDrawCanvas(): boolean {
  if (canvasSupport === null) {
    try {
      canvasSupport = Boolean(document.createElement('canvas').getContext('2d'))
    } catch {
      canvasSupport = false
    }
  }
  return canvasSupport
}
