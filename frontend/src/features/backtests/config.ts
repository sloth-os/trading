/** The run configuration shared by backtests and optimizations, as form state. Pure functions. */
import { dec, tryDecimal } from '@/lib/format'

import { DEFAULT_RULES, rulesErrors, rulesFromSettings, rulesToSettings, type RulesErrors, type RulesState } from '../simulator/rules'
import { cleanSymbol, isSymbol } from '../strategies/spec'
import type { StrategySpec } from '../strategies/types'
import type { BacktestConfig } from './types'

export interface RunConfigState {
  symbols: string[]
  /** Typed into the field for one more symbol, but not added to the test. */
  draft: string
  start: string
  /** Empty: up to the latest bar. */
  end: string
  /** A decimal string: starting cash is ledger money. */
  initialCapital: string
  accountKind: 'cash' | 'margin'
  benchmark: string
  dataMode: 'market' | 'synthetic'
  /** Annual risk-free rate in percent. */
  riskFreePct: string
  /** Parameter overrides as typed; empty keeps the strategy's value. */
  params: Record<string, string>
  /** Commission, slippage and trading rules; the simulator's defaults when false. */
  customRules: boolean
  rules: RulesState
}

export interface RunLimits {
  maxSymbols: number
  maxYears: number
}

export const DEFAULT_LIMITS: RunLimits = { maxSymbols: 50, maxYears: 30 }

function isoDate(date: Date): string {
  return date.toISOString().slice(0, 10)
}

export function defaultRunConfig(spec: StrategySpec | null, options: { today?: Date; benchmark?: string; dataMode?: 'market' | 'synthetic' } = {}): RunConfigState {
  const today = options.today ?? new Date()
  const start = new Date(Date.UTC(today.getUTCFullYear() - 3, today.getUTCMonth(), today.getUTCDate()))
  return {
    symbols: Array.isArray(spec?.universe) ? [...spec.universe] : [],
    draft: '',
    start: isoDate(start),
    end: isoDate(today),
    initialCapital: '100000',
    accountKind: 'cash',
    benchmark: options.benchmark ?? 'SPY',
    dataMode: options.dataMode ?? 'market',
    riskFreePct: '0',
    params: {},
    customRules: false,
    rules: DEFAULT_RULES,
  }
}

const percentText = (fraction: unknown): string => {
  const parsed = tryDecimal(typeof fraction === 'number' || typeof fraction === 'string' ? String(fraction) : '')
  return parsed ? dec.toPlainString(dec.stripZeros(dec.mul(parsed, '100'))) : '0'
}

/** The form state that reproduces a stored configuration ("run again"). */
export function runConfigFrom(config: Record<string, unknown>, spec: StrategySpec | null): RunConfigState {
  const base = defaultRunConfig(spec)
  const settings = typeof config.settings === 'object' && config.settings !== null ? (config.settings as Record<string, unknown>) : {}
  const params = typeof config.params === 'object' && config.params !== null ? (config.params as Record<string, unknown>) : {}
  return {
    symbols: Array.isArray(config.symbols) ? config.symbols.map(String) : base.symbols,
    draft: '',
    start: typeof config.start === 'string' ? config.start : base.start,
    end: typeof config.end === 'string' ? config.end : '',
    initialCapital: tryDecimal(String(config.initial_capital ?? '')) ? String(config.initial_capital) : base.initialCapital,
    accountKind: config.account_kind === 'margin' ? 'margin' : 'cash',
    benchmark: typeof config.benchmark === 'string' ? config.benchmark : '',
    dataMode: config.data_mode === 'synthetic' ? 'synthetic' : 'market',
    riskFreePct: percentText(config.risk_free_rate),
    params: Object.fromEntries(Object.entries(params).map(([name, value]) => [name, String(value)])),
    customRules: Object.keys(settings).length > 0,
    rules: Object.keys(settings).length > 0 ? rulesFromSettings(settings) : DEFAULT_RULES,
  }
}

/** Whether the test accepts short entries: the simulator's default rules do not. */
export const allowsShort = (state: RunConfigState): boolean => state.accountKind === 'margin' && state.customRules && state.rules.allowShort

export type RunConfigErrors = Partial<Record<'symbols' | 'draft' | 'start' | 'end' | 'initialCapital' | 'benchmark' | 'riskFreePct' | 'params', string>> & { rules?: RulesErrors }

const DATE = /^\d{4}-\d{2}-\d{2}$/

/** Names a text that was added as it was typed and cannot be a symbol. */
export function wrongSymbol(symbols: readonly string[]): string | undefined {
  const wrong = symbols.find((symbol) => !isSymbol(symbol))
  return wrong === undefined ? undefined : `“${wrong}” is not a symbol. Remove it, and search for the company or the fund by its name.`
}

export function validateRunConfig(state: RunConfigState, limits: RunLimits = DEFAULT_LIMITS, today: Date = new Date()): RunConfigErrors {
  const errors: RunConfigErrors = {}
  if (state.symbols.length === 0) errors.symbols = 'Add at least one symbol.'
  else if (state.symbols.length > limits.maxSymbols) errors.symbols = `At most ${limits.maxSymbols} symbols can be tested at once.`
  else if (wrongSymbol(state.symbols)) errors.symbols = wrongSymbol(state.symbols)
  if (state.draft.trim() !== '') errors.draft = `“${state.draft.trim()}” is not part of the test yet. Add it, or empty the field.`
  if (state.benchmark.trim() !== '' && !isSymbol(cleanSymbol(state.benchmark))) errors.benchmark = 'Enter one symbol, such as SPY, or leave the field empty.'
  if (!DATE.test(state.start)) errors.start = 'Choose the first day of the test.'
  if (state.end !== '' && !DATE.test(state.end)) errors.end = 'Choose the last day, or leave it empty for the latest bar.'
  if (!errors.start && !errors.end) {
    const end = state.end === '' ? isoDate(today) : state.end
    if (end <= state.start) errors.end = 'The end must be after the start.'
    else if (Number(end.slice(0, 4)) - Number(state.start.slice(0, 4)) > limits.maxYears) errors.start = `A test covers at most ${limits.maxYears} years.`
  }
  const capital = tryDecimal(state.initialCapital)
  if (!capital || dec.sign(capital) <= 0) errors.initialCapital = 'Enter the starting capital.'
  const riskFree = tryDecimal(state.riskFreePct === '' ? '0' : state.riskFreePct)
  if (!riskFree || dec.cmp(riskFree, '-5') < 0 || dec.cmp(riskFree, '25') > 0) errors.riskFreePct = 'Between −5% and 25%.'
  if (Object.values(state.params).some((text) => text.trim() !== '' && !tryDecimal(text))) errors.params = 'Parameter values must be numbers.'
  const rules = state.customRules ? rulesErrors(state.rules, state.accountKind) : {}
  if (Object.keys(rules).length > 0) errors.rules = rules
  return errors
}

/** The API's `BacktestConfig` for this state. Call after `validateRunConfig` found nothing. */
export function toBacktestConfig(state: RunConfigState): BacktestConfig {
  const params: Record<string, number> = {}
  for (const [name, text] of Object.entries(state.params)) {
    if (text.trim() !== '' && tryDecimal(text)) params[name] = Number(text)
  }
  const riskFree = dec.div(state.riskFreePct === '' ? '0' : state.riskFreePct, '100', 6)
  return {
    symbols: state.symbols,
    start: state.start,
    end: state.end === '' ? null : state.end,
    // Starting cash stays a decimal string end to end.
    initial_capital: dec.toPlainString(tryDecimal(state.initialCapital) ?? dec.decimal('100000')),
    account_kind: state.accountKind,
    benchmark: state.benchmark.trim() === '' ? null : cleanSymbol(state.benchmark),
    params,
    settings: state.customRules ? rulesToSettings(state.rules, state.accountKind) : {},
    data_mode: state.dataMode,
    risk_free_rate: riskFree ? Number(dec.toPlainString(riskFree)) : 0,
  }
}
