/** The analyst's structured signal, read defensively: it is model output that the server validated. */
export interface Signal {
  rating: string
  /** 0 to 1, or null when absent. */
  confidence: number | null
  horizon: string
  thesis: string
  bullPoints: string[]
  bearPoints: string[]
  support: number[]
  resistance: number[]
  catalysts: string[]
  risks: string[]
  dataGaps: string[]
  plan: { action: string; entry: number | null; stop: number | null; target: number | null; positionSizePct: number | null } | null
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item.trim() !== '') : []
}

function numbers(value: unknown): number[] {
  return Array.isArray(value) ? value.filter((item): item is number => typeof item === 'number' && Number.isFinite(item)) : []
}

function number(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null
}

/** Null when the analysis has no signal (not finished, failed, refused). */
export function parseSignal(raw: unknown): Signal | null {
  const data = record(raw)
  if (!data || typeof data.rating !== 'string') return null
  const levels = record(data.key_levels) ?? {}
  const plan = record(data.plan)
  const confidence = number(data.confidence)
  return {
    rating: data.rating,
    confidence: confidence === null ? null : Math.min(1, Math.max(0, confidence)),
    horizon: typeof data.horizon === 'string' ? data.horizon : '',
    thesis: typeof data.thesis === 'string' ? data.thesis : '',
    bullPoints: strings(data.bull_points),
    bearPoints: strings(data.bear_points),
    // The nearest level first: supports from the highest down, resistances from the lowest up.
    support: numbers(levels.support).sort((a, b) => b - a),
    resistance: numbers(levels.resistance).sort((a, b) => a - b),
    catalysts: strings(data.catalysts),
    risks: strings(data.risks),
    dataGaps: strings(data.data_gaps),
    plan: plan && typeof plan.action === 'string' ? { action: plan.action, entry: number(plan.entry), stop: number(plan.stop), target: number(plan.target), positionSizePct: number(plan.position_size_pct) } : null,
  }
}

export type RatingDirection = 'up' | 'down' | 'flat'

export const RATINGS: Record<string, { label: string; direction: RatingDirection; strong: boolean }> = {
  strong_buy: { label: 'Strong buy', direction: 'up', strong: true },
  buy: { label: 'Buy', direction: 'up', strong: false },
  hold: { label: 'Hold', direction: 'flat', strong: false },
  neutral: { label: 'Neutral', direction: 'flat', strong: false },
  sell: { label: 'Sell', direction: 'down', strong: false },
  strong_sell: { label: 'Strong sell', direction: 'down', strong: true },
}

export function ratingOf(rating: string): { label: string; direction: RatingDirection; strong: boolean } {
  return RATINGS[rating] ?? { label: rating.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()), direction: 'flat', strong: false }
}

export function confidenceLabel(confidence: number): string {
  if (confidence >= 0.75) return 'High'
  if (confidence >= 0.5) return 'Moderate'
  if (confidence >= 0.25) return 'Low'
  return 'Very low'
}
