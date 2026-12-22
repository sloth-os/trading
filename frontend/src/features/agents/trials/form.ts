/** The form of a trial: its state, what is wrong with it, and the request it makes. */
import type { TrialInput } from './api'

export interface TrialFormState {
  market: 'history' | 'generated'
  /** History only. */
  start: string
  end: string
  /** Generated market only. */
  sessions: string
  symbols: string[]
  decideEvery: string
  repetitions: string
  compare: boolean
  strategyId: number | null
  strategyVersion: number | null
}

export type TrialFormErrors = Partial<Record<'start' | 'end' | 'sessions' | 'symbols' | 'decideEvery' | 'repetitions' | 'strategy', string>>

export const MIN_REPETITIONS = 2
export const MAX_REPETITIONS = 10
const MAX_DECIDE_EVERY = 60

export const isGeneratedSymbol = (symbol: string) => symbol.toUpperCase().startsWith('SYN-')

/** Three months that ended a week ago: that far back every calendar has completed sessions. */
export function defaultTrialForm(symbols: readonly string[], today: Date = new Date()): TrialFormState {
  const day = (offset: number) => new Date(today.getTime() - offset * 86_400_000).toISOString().slice(0, 10)
  return { market: 'history', start: day(98), end: day(7), sessions: '60', symbols: symbols.filter(isGeneratedSymbol), decideEvery: '5', repetitions: '5', compare: false, strategyId: null, strategyVersion: null }
}

const whole = (text: string, min: number, max: number) => /^\d+$/.test(text.trim()) && Number(text) >= min && Number(text) <= max

export function validateTrialForm(state: TrialFormState, sameMarket: boolean, today: string = new Date().toISOString().slice(0, 10)): TrialFormErrors {
  const errors: TrialFormErrors = {}
  if (!whole(state.repetitions, MIN_REPETITIONS, MAX_REPETITIONS)) errors.repetitions = `A whole number from ${MIN_REPETITIONS} to ${MAX_REPETITIONS}.`
  if (state.compare && state.strategyId === null) errors.strategy = 'Choose a strategy, or switch the comparison off.'
  // Market, days, rhythm and cash are those of the other trial.
  if (sameMarket) return errors
  if (!whole(state.decideEvery, 1, MAX_DECIDE_EVERY)) errors.decideEvery = `A whole number from 1 to ${MAX_DECIDE_EVERY}.`
  if (state.market === 'generated') {
    if (!whole(state.sessions, 2, 1000)) errors.sessions = 'A whole number, at least 2.'
    if (state.symbols.length === 0) errors.symbols = 'Add at least one generated symbol (SYN-…).'
    return errors
  }
  if (!state.start) errors.start = 'Choose the first day.'
  if (!state.end) errors.end = 'Choose the last day.'
  else if (state.end >= today) errors.end = 'The last day must be in the past.'
  else if (state.start && state.end <= state.start) errors.end = 'The last day must follow the first one.'
  return errors
}

export function toTrialInput(state: TrialFormState, sameMarketAs: number | null): TrialInput {
  const strategy = state.compare && state.strategyId !== null ? { strategy_id: state.strategyId, strategy_version: state.strategyVersion } : {}
  const repetitions = Number(state.repetitions)
  if (sameMarketAs !== null) return { same_market_as_id: sameMarketAs, repetitions, ...strategy } as TrialInput
  const common = { decide_every: Number(state.decideEvery), repetitions, ...strategy }
  if (state.market === 'generated') return { market: 'generated', sessions: Number(state.sessions), symbols: state.symbols, ...common } as TrialInput
  return { market: 'history', start: state.start, end: state.end, ...common } as TrialInput
}
