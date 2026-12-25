/** The figures of a trial in sentences. They say what was counted and never that something is proven. */
import type { TimeSeries } from '@/charts'
import { counted, formatDate, formatMoney, formatNumber, formatPercent } from '@/lib/format'

import type { Alternative, Spread, Trial, TrialDetail, TrialPlan } from './api'

export const percent = (value: number) => formatPercent(value, { decimals: 1, sign: 'always' })
export const count = (value: number) => formatNumber(value, { decimals: Number.isInteger(value) ? 0 : 1 })
export const money = (value: number) => formatMoney(value, { decimals: 2 })

/** `−3.0% to +8.0%`, or the one value when all repetitions agree. */
export function rangeText(spread: Spread, format: (value: number) => string): string {
  const low = format(spread.low)
  const high = format(spread.high)
  return low === high ? `${low} in every repetition` : `${low} to ${high}`
}

export function alternativeName(alternative: Pick<Alternative, 'key' | 'label' | 'symbols'>): string {
  if (alternative.key === 'benchmark') return `Holding ${alternative.symbols[0] ?? alternative.label}`
  if (alternative.key === 'equal_parts') return 'Holding the agent’s symbols in equal parts'
  return `Strategy “${alternative.label}”`
}

export function marketText(trial: Pick<Trial | TrialPlan, 'market' | 'first_session' | 'last_session' | 'sessions' | 'decide_every'>): string {
  const rhythm = trial.decide_every === 1 ? 'a decision before every session' : `a decision every ${trial.decide_every} sessions`
  return `${trial.market === 'generated' ? 'Generated market' : 'History'}, ${counted(trial.sessions, 'session')} from ${formatDate(trial.first_session)} to ${formatDate(trial.last_session)}, ${rhythm}`
}

export function progressText(trial: Trial): string {
  if (trial.status === 'queued') return 'Waiting for its turn'
  if (trial.finished_repetitions >= trial.repetitions) return 'Computing the alternatives'
  if (trial.current_repetition === 0) return 'Preparing the first repetition'
  return `Repetition ${trial.current_repetition} of ${trial.repetitions}, session ${trial.current_session} of ${trial.sessions}`
}

/** Finished sessions of all repetitions, 0 to 1. */
export function progressShare(trial: Trial): number {
  const underWay = trial.current_repetition > trial.finished_repetitions ? trial.current_session : 0
  return Math.min(1, (trial.finished_repetitions * trial.sessions + underWay) / (trial.repetitions * trial.sessions))
}

/** What the estimate rests on, as part of the sentence "About … tokens". */
export function tokensText({ tokens, runs }: TrialPlan): string {
  const total = tokens.total.toLocaleString('en-US')
  const each = tokens.per_run.toLocaleString('en-US')
  if (tokens.basis === 'measured') return `About ${total} tokens: ${counted(runs, 'run')} of ${each}, the average of ${counted(tokens.measured_runs, 'finished run')} of this agent with the same model.`
  return `At most ${total} tokens: ${counted(runs, 'run')} of up to ${each}, the budget per run. This agent has no finished run with this model yet, so there is no average; most runs use far less.`
}

export function allowanceText({ allowance, tokens }: TrialPlan): string | null {
  if (allowance === null) return null
  if (allowance.remaining === null) return 'The model is shared and your allowance is not limited.'
  if (allowance.limit === 0) return 'The model is shared, and the shared models are switched off for your account: choose a provider of your own for this agent.'
  const left = `The model is shared: ${allowance.remaining.toLocaleString('en-US')} of today’s ${allowance.limit.toLocaleString('en-US')} tokens are left.`
  if (allowance.remaining >= tokens.total) return left
  return tokens.basis === 'measured' ? `${left} That is less than the estimate: the trial would stop on the way and keep the finished repetitions.` : `${left} That is less than the upper bound: the trial stops on the way, with the finished repetitions kept, if the runs use that much.`
}

/** What the figures leave open when the agent could not decide every time. */
export function failedText(trial: Pick<TrialDetail, 'failed_runs' | 'results'>): string | null {
  if (trial.failed_runs === 0) return null
  const runs = trial.results.reduce((sum, row) => sum + row.usage.runs, 0)
  return `${trial.failed_runs} of ${counted(runs, 'run')} did not succeed. The agent decided nothing there and kept what it had, so these figures also show the failures of its model. The table of the repetitions says where they happened.`
}

/** Why the repetitions of the demo model are all the same. */
export const DEMO_TEXT = 'The demo model always answers the same, so all repetitions are equal and the spread is zero for that reason. A real model decides differently from one repetition to the next; connect one to see by how much.'

export function limitsText(trial: Pick<Trial, 'finished_repetitions'>): string {
  return `The repetitions differ only in the answers of the model: same start, market and rules, and none knows of the others. So the range shows how much of the result was chance in those answers. ${counted(trial.finished_repetitions, 'repetition is', 'repetitions are')} few, and more of them can only widen the range. All of them cover one period, so they do not show how the agent would do in another one.`
}

/** The two trials in one sentence about their returns, without a claim of significance. */
export function comparisonText(one: Trial, other: Trial): string | null {
  const a = one.spreads.total_return
  const b = other.spreads.total_return
  if (a === null || b === null) return null
  if (a.median === b.median && a.low === b.low && a.high === b.high) return 'Both trials have the same median and the same range.'
  const overlap = a.low <= b.high && b.low <= a.high
  return overlap
    ? 'The ranges of the returns overlap: repeating either trial could turn the order of the medians around.'
    : 'The ranges of the returns do not overlap. That is a hint, not a proof: the repetitions are few and cover one period.'
}

const sorted = (value: object | null | undefined) => JSON.stringify(Object.entries(value ?? {}).sort(([a], [b]) => (a < b ? -1 : 1)))

/** What else differs between two trials besides the model and the instructions; `null` when nothing does. */
export function differencesText(one: TrialDetail, other: TrialDetail): string | null {
  const symbols = ({ config }: TrialDetail) => JSON.stringify([config.universe?.mode, ...[...(config.universe?.symbols ?? [])].sort()])
  const differ = [
    symbols(one) !== symbols(other) && 'the symbols of the agent',
    (sorted(one.config.risk) !== sorted(other.config.risk) || sorted(one.config.budgets) !== sorted(other.config.budgets)) && 'its limits and budgets',
    (one.account_kind !== other.account_kind || sorted(one.account_settings) !== sorted(other.account_settings)) && 'the trading rules of the account, such as costs and margin',
  ].filter((item) => item !== false)
  if (differ.length === 0) return null
  return `These differ as well and can be the reason for a different result: ${differ.join('; ')}.`
}

const points = (days: readonly string[], curve: readonly number[]) => curve.flatMap((value, index) => (days[index] === undefined ? [] : [{ time: days[index], value: value - 1 }]))

/** Fixed colours: an alternative keeps its own when another one has no result. */
const SLOTS: Record<Alternative['key'], number> = { benchmark: 1, equal_parts: 2, strategy: 3 }

/** Thin grey lines for the repetitions, the alternatives in colour, and the median as the strong line on top. */
export function trialSeries(trial: TrialDetail): TimeSeries[] {
  const repetitions: TimeSeries[] = trial.results.map((item) => ({ id: `repetition-${item.number}`, name: `Repetition ${item.number}`, data: points(trial.days, item.curve), tone: 'context', weight: 'thin', group: trial.results.length === 1 ? 'The first repetition' : `Each of the ${trial.results.length} repetitions` }))
  const alternatives: TimeSeries[] = (trial.alternatives ?? []).flatMap((item) => (item.curve === null ? [] : [{ id: item.key, name: alternativeName(item), data: points(trial.days, item.curve), slot: SLOTS[item.key] }]))
  const median: TimeSeries[] = trial.median_curve === null ? [] : [{ id: 'median', name: 'Median of the repetitions', data: points(trial.days, trial.median_curve), slot: 0, weight: 'strong' }]
  return [...repetitions, ...alternatives, ...median]
}

/** Two trials over the same days: for each its median, and thin lines for the lowest and highest value of each day. */
export function comparisonSeries(trials: readonly [TrialDetail, TrialDetail]): TimeSeries[] {
  return trials.flatMap((trial, slot) => {
    if (trial.median_curve === null) return []
    const name = trialName(trial)
    const edge = (label: string, pick: (...values: number[]) => number): TimeSeries => ({
      id: `${trial.id}-${label}`, name: `${name}, ${label}`, slot, weight: 'thin', group: `${name}: lowest and highest`,
      data: points(trial.days, trial.days.map((_day, index) => pick(...trial.results.map((item) => item.curve[index] ?? Number.NaN)))),
    })
    return [edge('lowest', Math.min), edge('highest', Math.max), { id: `${trial.id}-median`, name: `${name}: median`, data: points(trial.days, trial.median_curve), slot, weight: 'strong' as const }]
  })
}

export const modelName = (trial: Pick<Trial, 'provider' | 'model'>) => (trial.provider.demo ? 'Demo model (not an LLM)' : `${trial.model} (${trial.provider.name})`)
export const trialName = (trial: Pick<Trial, 'id' | 'agent_name'>) => `Trial ${trial.id}, ${trial.agent_name}`
