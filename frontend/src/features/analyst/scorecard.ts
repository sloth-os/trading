/** Reading a scorecard in words. Pure functions. */
import { formatNumber, formatPercent } from '@/lib/format'

import type { FollowedSessions, Scorecard, ScorecardFilter, WorldFilter } from './api'

export const FOLLOWED: readonly FollowedSessions[] = [5, 21, 63]
export const SESSION_MEANING: Record<FollowedSessions, string> = { 5: 'a week', 21: 'a month', 63: 'three months' }

const count = (value: number) => formatNumber(value, { decimals: 0 })
export const share = (value: number) => formatPercent(value, { decimals: 0 })

/** Why a share or a median is missing. */
export function tooFew(have: number, minimum: number): string {
  return `Given from ${minimum} on; there ${have === 1 ? 'is 1' : `are ${count(have)}`} so far.`
}

export function readFilter(params: URLSearchParams): ScorecardFilter {
  const sessions = Number(params.get('sessions'))
  const world = params.get('world') ?? ''
  return {
    sessions: FOLLOWED.find((item) => item === sessions) ?? 21,
    model: params.get('model') ?? '',
    world: world === 'live' || world === 'replay' ? world : /^[1-9]\d{0,15}$/.test(world) ? Number(world) : 'all',
  }
}

export function bandLabel(band: { low: number; high: number }): string {
  if (band.low === 0) return `Below ${share(band.high)}`
  return band.high === 1 ? `${share(band.low)} and more` : `${share(band.low)} to ${share(band.high)}`
}

/** The honest comparison: the analyst against someone who always says the same. */
export function verdict(card: Scorecard): string | null {
  const { direction, symbols } = card.summary
  if (direction.right_share === null || direction.frequent_share === null || direction.frequent === null) return null
  const always = `Whoever had always said “${direction.frequent}” would have been right in ${share(direction.frequent_share)} of the same cases`
  const analyst = `The analyst named the right direction in ${share(direction.right_share)} of ${count(direction.count)} cases.`
  if (direction.right_share <= direction.frequent_share) return `${analyst} ${always}, without reading a single report. So far the ratings say no more about the direction than that.`
  return `${analyst} ${always}. The analyst did better, but over ${symbols === 1 ? 'one symbol' : `${count(symbols)} symbols`} and in overlapping periods that can still be luck.`
}

export function worldLabel(world: { id: number; name: string; kind: string }): string {
  if (world.kind === 'live') return 'Live market'
  return world.name || `Deleted replay ${world.id}`
}

export function worldChoices(card: Scorecard | undefined, chosen: WorldFilter): { value: string; label: string }[] {
  const replays = (card?.worlds ?? []).filter((world) => world.kind === 'replay')
  const options = [
    { value: 'all', label: 'All worlds' },
    { value: 'live', label: 'Live market' },
    { value: 'replay', label: 'All replays' },
    ...replays.map((world) => ({ value: String(world.id), label: worldLabel(world) })),
  ]
  // A link may name a world that the list does not have: the filter still shows what it is set to.
  if (!options.some((option) => option.value === String(chosen))) options.push({ value: String(chosen), label: `World ${chosen}` })
  return options
}
