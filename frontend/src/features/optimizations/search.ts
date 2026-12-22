/** The search settings of an optimization as form state. Pure functions. */
import { tryDecimal } from '@/lib/format'

import { searchRanges } from '../strategies/spec'
import type { StrategySpec } from '../strategies/types'
import type { Objective, OptimizationConfig, Trial } from './types'

export interface RangeState {
  include: boolean
  min: string
  max: string
  step: string
}

export interface SearchState {
  objective: Objective
  method: 'grid' | 'random'
  maxTrials: string
  minTrades: string
  /** How the choice is checked on data the search never saw. */
  validation: 'holdout' | 'walk_forward'
  /** Sessions of each training and each test part of a walk-forward analysis. */
  trainBars: string
  testBars: string
  windowStart: 'rolling' | 'anchored'
  /** Share of the window held out, in percent. */
  oosPct: string
  seed: string
  ranges: Record<string, RangeState>
}

export const DEFAULT_SEARCH: SearchState = { objective: 'sharpe', method: 'grid', maxTrials: '200', minTrades: '10', validation: 'holdout', trainBars: '252', testBars: '63', windowStart: 'rolling', oosPct: '30', seed: '0', ranges: {} }

/** One row per parameter of the spec; those with a declared search range start included. */
export function rangesFromSpec(spec: StrategySpec | null): Record<string, RangeState> {
  const declared = searchRanges(spec?.params)
  const out: Record<string, RangeState> = {}
  for (const [name, param] of Object.entries(spec?.params ?? {})) {
    const range = declared[name]
    out[name] = range
      ? { include: true, min: String(range.min), max: String(range.max), step: String(range.step) }
      : { include: false, min: param?.min != null ? String(param.min) : '', max: param?.max != null ? String(param.max) : '', step: param?.step != null ? String(param.step) : '' }
  }
  return out
}

const num = (text: string): number | null => (tryDecimal(text) ? Number(text) : null)

/** Values a range visits: `floor((max − min) / step) + 1`, or null while the range is incomplete. */
export function rangeCount(range: RangeState): number | null {
  const min = num(range.min)
  const max = num(range.max)
  const step = num(range.step)
  if (min === null || max === null || step === null || step <= 0 || max < min) return null
  return Math.floor((max - min) / step + 1e-9) + 1
}

/** Number of parameter sets in the full grid of the included ranges. */
export function gridSize(ranges: Record<string, RangeState>): number | null {
  const included = Object.values(ranges).filter((range) => range.include)
  if (included.length === 0) return null
  let total = 1
  for (const range of included) {
    const count = rangeCount(range)
    if (count === null) return null
    total *= count
  }
  return total
}

export type SearchErrors = Partial<Record<'ranges' | 'maxTrials' | 'minTrades' | 'oosPct' | 'trainBars' | 'testBars' | 'seed', string>> & { range?: Record<string, string> }

export function validateSearch(state: SearchState): SearchErrors {
  const errors: SearchErrors = {}
  const included = Object.entries(state.ranges).filter(([, range]) => range.include)
  if (included.length === 0) errors.ranges = 'Include at least one parameter to search.'
  const perRange: Record<string, string> = {}
  for (const [name, range] of included) {
    const min = num(range.min)
    const max = num(range.max)
    const step = num(range.step)
    if (min === null || max === null || step === null) perRange[name] = 'Enter a minimum, a maximum and a step.'
    else if (step <= 0) perRange[name] = 'The step must be above zero.'
    else if (max <= min) perRange[name] = 'The maximum must be above the minimum.'
  }
  if (Object.keys(perRange).length > 0) errors.range = perRange
  const trials = num(state.maxTrials)
  if (trials === null || !Number.isInteger(trials) || trials < 1 || trials > 1000) errors.maxTrials = 'Between 1 and 1,000.'
  const trades = num(state.minTrades === '' ? '0' : state.minTrades)
  if (trades === null || !Number.isInteger(trades) || trades < 0 || trades > 10000) errors.minTrades = 'Between 0 and 10,000.'
  if (state.validation === 'walk_forward') {
    const train = num(state.trainBars)
    if (train === null || !Number.isInteger(train) || train < 60 || train > 5000) errors.trainBars = 'Between 60 and 5,000 sessions.'
    const test = num(state.testBars)
    if (test === null || !Number.isInteger(test) || test < 20 || test > 2500) errors.testBars = 'Between 20 and 2,500 sessions.'
  } else {
    const oos = num(state.oosPct === '' ? '0' : state.oosPct)
    if (oos === null || oos < 0 || oos > 50) errors.oosPct = 'Between 0 % and 50 %.'
  }
  if (state.seed !== '' && (num(state.seed) === null || !Number.isInteger(num(state.seed)))) errors.seed = 'A whole number.'
  return errors
}

export function toOptimizationConfig(state: SearchState, backtest: OptimizationConfig['backtest']): OptimizationConfig {
  const walkForward = state.validation === 'walk_forward'
  const params: Record<string, { min: number; max: number; step: number }> = {}
  for (const [name, range] of Object.entries(state.ranges)) {
    if (range.include) params[name] = { min: Number(range.min), max: Number(range.max), step: Number(range.step) }
  }
  return {
    backtest,
    method: state.method,
    max_trials: Number(state.maxTrials),
    objective: state.objective,
    min_trades: Number(state.minTrades === '' ? '0' : state.minTrades),
    params,
    oos_fraction: walkForward ? 0 : Number(state.oosPct === '' ? '0' : state.oosPct) / 100,
    ...(walkForward ? { walk_forward: { train_bars: Number(state.trainBars), test_bars: Number(state.testBars), anchored: state.windowStart === 'anchored' } } : {}),
    seed: Number(state.seed === '' ? '0' : state.seed),
  }
}

export function paramsLabel(params: Record<string, number>): string {
  return Object.entries(params)
    .map(([name, value]) => `${name} = ${value}`)
    .join(', ')
}

/** The out-of-sample result is "much weaker" when its Sharpe is below half the in-sample value. */
export function weakerOutOfSample(trial: Trial): boolean {
  const inside = trial.in_sample?.sharpe
  const outside = trial.out_of_sample?.sharpe
  if (typeof inside !== 'number' || typeof outside !== 'number') return false
  return inside > 0 && outside < inside / 2
}
