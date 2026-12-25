/**
 * The agent form's state, defaults, validation and conversion to the API's configuration. Percentages are
 * entered as percent (10 = 10 % of equity) and sent as fractions; these are limits, not ledger amounts.
 */
import { counted } from '@/lib/format'
import type { ConfirmOptions } from '@/ui'

import type { Agent, AgentConfig, AgentInput } from './api'

export type ScheduleKind = 'after_close' | 'market_open' | 'market_close' | 'interval' | 'daily'
export type OrderTypeName = 'market' | 'limit' | 'stop' | 'stop_limit' | 'trailing_stop'
export type Autonomy = 'propose' | 'execute'

export const ORDER_TYPES: readonly { value: OrderTypeName; label: string }[] = [
  { value: 'market', label: 'Market' },
  { value: 'limit', label: 'Limit' },
  { value: 'stop', label: 'Stop' },
  { value: 'stop_limit', label: 'Stop limit' },
  { value: 'trailing_stop', label: 'Trailing stop' },
]

export const SCHEDULE_KINDS: readonly { value: ScheduleKind; label: string; description: string }[] = [
  { value: 'after_close', label: 'After each session close', description: 'Once per trading day, 25 minutes after the close, on the day’s final prices.' },
  { value: 'market_open', label: 'After the market opens', description: 'Once per trading day, a number of minutes after the open.' },
  { value: 'market_close', label: 'Before the market closes', description: 'Once per trading day, a number of minutes before the close.' },
  { value: 'interval', label: 'At a fixed interval', description: 'Every N minutes (at least 5), by default only while the regular session is open.' },
  { value: 'daily', label: 'Daily at a set time', description: 'Every calendar day at a time in UTC, for markets that never close.' },
]

export const MAX_UNIVERSE = 30
export const MAX_INSTRUCTION_CHARS = 8000
export const MIN_INTERVAL_MINUTES = 5

export interface AgentFormState {
  name: string
  accountId: number | null
  instructions: string
  universeMode: 'list' | 'any'
  symbols: string[]
  scheduleKind: ScheduleKind
  /** Offset (market open / close) or interval length, in minutes. */
  minutes: string
  /** HH:MM in UTC, for a daily schedule. */
  time: string
  sessionOnly: boolean
  /** Replay worlds: run after every N-th completed bar. */
  everyBars: string
  autonomy: Autonomy
  maxSteps: string
  maxTokensPerRun: string
  maxSeconds: string
  allowedOrderTypes: OrderTypeName[]
  allowShort: boolean
  maxOrderPct: string
  maxPositionPct: string
  maxGrossLeverage: string
  maxOrdersPerRun: string
  maxOrdersPerDay: string
  dailyLossLimitPct: string
  maxDrawdownPct: string
  providerId: number | null
  model: string
}

/** The server's defaults, with the reason each limit exists. Shown beside the fields. */
export const RISK_HELP = {
  maxOrderPct: { label: 'Largest single order', unit: '% of equity', fallback: '10', why: 'Caps the notional of one order, so a single decision cannot move a large part of the account.' },
  maxPositionPct: { label: 'Largest position', unit: '% of equity', fallback: '25', why: 'Caps the value of one position after an order, which keeps the account diversified.' },
  maxGrossLeverage: { label: 'Gross leverage', unit: '× equity', fallback: '1', why: 'Long plus short exposure relative to equity. 1 means the agent never borrows.' },
  maxOrdersPerRun: { label: 'Orders per run', unit: 'orders', fallback: '5', why: 'Stops a confused run from flooding the order book.' },
  maxOrdersPerDay: { label: 'Orders per day', unit: 'orders', fallback: '20', why: 'A daily ceiling across all runs.' },
  dailyLossLimitPct: { label: 'Daily loss limit', unit: '% of equity', fallback: '5', why: 'After this loss in one day, only orders that reduce positions are allowed until the next session.' },
  maxDrawdownPct: { label: 'Drawdown stop', unit: '% from the peak', fallback: '25', why: 'When equity falls this far below the agent’s peak, the agent is paused.' },
} as const

export type RiskField = keyof typeof RISK_HELP

export function defaultAgentForm(accountId: number | null = null): AgentFormState {
  return {
    name: '',
    accountId,
    instructions: '',
    universeMode: 'list',
    symbols: [],
    scheduleKind: 'after_close',
    minutes: '0',
    time: '',
    sessionOnly: true,
    everyBars: '1',
    autonomy: 'propose',
    maxSteps: '12',
    maxTokensPerRun: '200000',
    maxSeconds: '180',
    allowedOrderTypes: ORDER_TYPES.map((type) => type.value),
    allowShort: false,
    maxOrderPct: RISK_HELP.maxOrderPct.fallback,
    maxPositionPct: RISK_HELP.maxPositionPct.fallback,
    maxGrossLeverage: RISK_HELP.maxGrossLeverage.fallback,
    maxOrdersPerRun: RISK_HELP.maxOrdersPerRun.fallback,
    maxOrdersPerDay: RISK_HELP.maxOrdersPerDay.fallback,
    dailyLossLimitPct: RISK_HELP.dailyLossLimitPct.fallback,
    maxDrawdownPct: RISK_HELP.maxDrawdownPct.fallback,
    providerId: null,
    model: '',
  }
}

/** A fraction as percent text without float noise: 0.1 -> "10", 0.125 -> "12.5". */
export function fractionToPercent(value: number | undefined, fallback: string): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  return String(Number((value * 100).toFixed(6)))
}

export function percentToFraction(text: string): number {
  return Number((Number(text) / 100).toFixed(8))
}

export function formFromAgent(agent: Agent): AgentFormState {
  const base = defaultAgentForm(agent.account_id)
  const { universe, schedule, budgets, risk } = agent.config
  return {
    ...base,
    name: agent.name,
    instructions: agent.instructions,
    universeMode: universe?.mode ?? 'list',
    symbols: [...(universe?.symbols ?? [])],
    scheduleKind: schedule?.kind ?? 'after_close',
    minutes: String(schedule?.minutes ?? 0),
    time: schedule?.time ?? '',
    sessionOnly: schedule?.session_only ?? true,
    everyBars: String(schedule?.every_bars ?? 1),
    autonomy: agent.config.autonomy ?? 'propose',
    maxSteps: String(budgets?.max_steps ?? base.maxSteps),
    maxTokensPerRun: String(budgets?.max_tokens_per_run ?? base.maxTokensPerRun),
    maxSeconds: String(budgets?.max_seconds ?? base.maxSeconds),
    allowedOrderTypes: [...(risk?.allowed_order_types ?? base.allowedOrderTypes)],
    allowShort: risk?.allow_short ?? false,
    maxOrderPct: fractionToPercent(risk?.max_order_pct, base.maxOrderPct),
    maxPositionPct: fractionToPercent(risk?.max_position_pct, base.maxPositionPct),
    maxGrossLeverage: String(risk?.max_gross_leverage ?? base.maxGrossLeverage),
    maxOrdersPerRun: String(risk?.max_orders_per_run ?? base.maxOrdersPerRun),
    maxOrdersPerDay: String(risk?.max_orders_per_day ?? base.maxOrdersPerDay),
    dailyLossLimitPct: fractionToPercent(risk?.daily_loss_limit_pct, base.dailyLossLimitPct),
    maxDrawdownPct: fractionToPercent(risk?.max_drawdown_pct, base.maxDrawdownPct),
    providerId: agent.provider_id,
    model: agent.model,
  }
}

export type AgentFormErrors = Partial<Record<'name' | 'accountId' | 'instructions' | 'symbols' | 'minutes' | 'time' | 'everyBars' | 'maxSteps' | 'maxTokensPerRun' | 'maxSeconds' | 'allowedOrderTypes' | RiskField, string>>

function wholeNumber(text: string, min: number, max: number): boolean {
  const value = Number(text)
  return text.trim() !== '' && Number.isInteger(value) && value >= min && value <= max
}

function inRange(text: string, minExclusive: number, max: number): boolean {
  const value = Number(text)
  return text.trim() !== '' && Number.isFinite(value) && value > minExclusive && value <= max
}

/** One of the two schedules is shown: bars for an account of a replay, a time of the day or an interval for any other. */
function scheduleErrors(state: AgentFormState, replay: boolean): AgentFormErrors {
  if (replay) return wholeNumber(state.everyBars, 1, 60) ? {} : { everyBars: 'Use a whole number of bars between 1 and 60.' }
  if (state.scheduleKind === 'interval' && !wholeNumber(state.minutes, MIN_INTERVAL_MINUTES, 1440)) return { minutes: `An interval is a whole number of minutes, at least ${MIN_INTERVAL_MINUTES}.` }
  if ((state.scheduleKind === 'market_open' || state.scheduleKind === 'market_close') && !wholeNumber(state.minutes, 0, 389)) return { minutes: 'Use a whole number of minutes between 0 and 389.' }
  if (state.scheduleKind === 'daily' && !/^([01]\d|2[0-3]):[0-5]\d$/.test(state.time)) return { time: 'Enter a time as HH:MM in UTC, for example 14:30.' }
  return {}
}

/** What is wrong with the fields that the form shows; `replay` says that the account is in a replay world. */
export function validateAgentForm(state: AgentFormState, replay = false): AgentFormErrors {
  const errors: AgentFormErrors = {}
  const name = state.name.trim()
  if (!name) errors.name = 'Give the agent a name.'
  else if (name.length > 100) errors.name = 'The name must have at most 100 characters.'
  if (state.accountId === null) errors.accountId = 'Choose the paper account the agent trades.'
  if (state.instructions.length > MAX_INSTRUCTION_CHARS) errors.instructions = `Instructions can have at most ${MAX_INSTRUCTION_CHARS} characters.`
  if (state.universeMode === 'list') {
    if (state.symbols.length === 0) errors.symbols = 'Add at least one symbol, or let the agent trade any symbol of its world.'
    else if (state.symbols.length > MAX_UNIVERSE) errors.symbols = `A universe can have at most ${MAX_UNIVERSE} symbols.`
  }
  Object.assign(errors, scheduleErrors(state, replay))
  if (!wholeNumber(state.maxSteps, 1, 30)) errors.maxSteps = 'Use a whole number between 1 and 30.'
  if (!wholeNumber(state.maxTokensPerRun, 1000, 2_000_000)) errors.maxTokensPerRun = 'Use a whole number between 1,000 and 2,000,000.'
  if (!wholeNumber(state.maxSeconds, 10, 600)) errors.maxSeconds = 'Use a whole number of seconds between 10 and 600.'
  if (state.allowedOrderTypes.length === 0) errors.allowedOrderTypes = 'Allow at least one order type.'
  for (const field of ['maxOrderPct', 'maxPositionPct', 'dailyLossLimitPct', 'maxDrawdownPct'] as const) {
    if (!inRange(state[field], 0, 100)) errors[field] = 'Enter a percentage above 0 and at most 100.'
  }
  if (errors.maxOrderPct === undefined && errors.maxPositionPct === undefined && Number(state.maxOrderPct) > Number(state.maxPositionPct)) errors.maxOrderPct = 'A single order cannot be larger than the largest position.'
  if (!inRange(state.maxGrossLeverage, 0, 4)) errors.maxGrossLeverage = 'Enter a number above 0 and at most 4.'
  if (!wholeNumber(state.maxOrdersPerRun, 1, 50)) errors.maxOrdersPerRun = 'Use a whole number between 1 and 50.'
  if (!wholeNumber(state.maxOrdersPerDay, 1, 500)) errors.maxOrdersPerDay = 'Use a whole number between 1 and 500.'
  else if (errors.maxOrdersPerRun === undefined && Number(state.maxOrdersPerRun) > Number(state.maxOrdersPerDay)) errors.maxOrdersPerRun = 'Orders per run cannot exceed orders per day.'
  return errors
}

/** The schedule that the form does not show for this account is stored as well: a wrong value in it goes back to its default. */
function toSchedule(state: AgentFormState, replay: boolean): AgentConfig['schedule'] {
  const hidden = scheduleErrors(state, !replay)
  const defaults = defaultAgentForm()
  const { scheduleKind, minutes, time, sessionOnly } = hidden.minutes || hidden.time ? defaults : state
  const usesMinutes = scheduleKind === 'interval' || scheduleKind === 'market_open' || scheduleKind === 'market_close'
  return { kind: scheduleKind, minutes: usesMinutes ? Number(minutes) : 0, time: scheduleKind === 'daily' ? time : null, session_only: sessionOnly, every_bars: Number(hidden.everyBars ? defaults.everyBars : state.everyBars) }
}

export function toAgentConfig(state: AgentFormState, replay = false): AgentConfig {
  return {
    universe: { mode: state.universeMode, symbols: state.universeMode === 'list' ? state.symbols : state.symbols.slice(0, MAX_UNIVERSE) },
    schedule: toSchedule(state, replay),
    autonomy: state.autonomy,
    budgets: { max_steps: Number(state.maxSteps), max_tokens_per_run: Number(state.maxTokensPerRun), max_seconds: Number(state.maxSeconds) },
    risk: {
      allowed_order_types: ORDER_TYPES.map((type) => type.value).filter((type) => state.allowedOrderTypes.includes(type)),
      allow_short: state.allowShort,
      max_order_pct: percentToFraction(state.maxOrderPct),
      max_position_pct: percentToFraction(state.maxPositionPct),
      max_gross_leverage: Number(state.maxGrossLeverage),
      max_orders_per_run: Number(state.maxOrdersPerRun),
      max_orders_per_day: Number(state.maxOrdersPerDay),
      daily_loss_limit_pct: percentToFraction(state.dailyLossLimitPct),
      max_drawdown_pct: percentToFraction(state.maxDrawdownPct),
    },
  }
}

export function toAgentInput(state: AgentFormState, replay = false): AgentInput {
  return { name: state.name.trim(), account_id: state.accountId as number, instructions: state.instructions.trim(), provider_id: state.providerId, model: state.model.trim(), config: toAgentConfig(state, replay) }
}

/** Adds symbols typed or pasted as "AAPL, msft  spy": upper-cased, de-duplicated, order kept. */
export function addSymbols(current: readonly string[], text: string): string[] {
  const next = [...current]
  for (const raw of text.split(/[\s,;]+/)) {
    const symbol = raw.trim().toUpperCase()
    if (symbol && symbol.length <= 32 && !next.includes(symbol)) next.push(symbol)
  }
  return next
}

/** What to confirm before the agent starts; null when it only proposes and nothing trades without approval. */
export function startConfirmation(agent: Agent): ConfirmOptions | null {
  if (agent.config.autonomy !== 'execute') return null
  return { title: `Start “${agent.name}” with autonomy “execute”?`, description: 'The agent will place simulated orders on its schedule without asking you, inside its risk limits.', confirmLabel: 'Start agent', tone: 'danger' }
}

/** The schedule in words, for the list and the detail page. */
export function describeSchedule(config: AgentConfig, replay: boolean): string {
  const schedule = config.schedule
  if (replay) {
    const bars = schedule?.every_bars ?? 1
    return bars === 1 ? 'After every bar of the replay' : `After every ${bars} bars of the replay`
  }
  const minutes = schedule?.minutes ?? 0
  switch (schedule?.kind ?? 'after_close') {
    case 'market_open':
      return minutes === 0 ? 'At the market open' : `${counted(minutes, 'minute')} after the open`
    case 'market_close':
      return minutes === 0 ? 'At the market close' : `${counted(minutes, 'minute')} before the close`
    case 'interval':
      return `Every ${counted(minutes, 'minute')}${schedule?.session_only === false ? '' : ' during the regular session'}`
    case 'daily':
      return `Daily at ${schedule?.time ?? '00:00'} UTC`
    default:
      return 'After each session close'
  }
}
