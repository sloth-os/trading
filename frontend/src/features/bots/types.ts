/** Types of bots (deployments): aliases of the generated schemas and the shape of a run's signals. */
import type { components } from '@/lib/api/schema'

type Schemas = components['schemas']

export type Deployment = Schemas['DeploymentOut']
export type DeploymentRun = Schemas['DeploymentRunOut']
export type DeploymentStatus = Deployment['status']

export interface OrderIntent {
  symbol: string
  side: string
  tag?: string
  ref_price?: number
  qty?: number
  notional?: number
  reduce_only?: boolean
}

export interface Rejection {
  symbol?: string
  side?: string
  tag?: string
  reason?: string
  order_id?: number | null
}

/** What one evaluation found: the rules that fired per symbol, the orders it wanted and what was refused. */
export interface RunSignals {
  fired?: Record<string, string[]>
  intents?: OrderIntent[]
  rejections?: Rejection[]
  notes?: string[]
  manual?: boolean
}

export function signalsOf(run: DeploymentRun | undefined | null): RunSignals {
  return (run?.signals ?? {}) as RunSignals
}

const RULES: Record<string, string> = {
  long_entry: 'Long entry',
  long_exit: 'Long exit',
  short_entry: 'Short entry',
  short_exit: 'Short exit',
  time_stop: 'Time stop',
  rebalance: 'Rebalance',
  drawdown_stop: 'Drawdown stop',
  entry_long: 'Long entry',
  entry_short: 'Short entry',
  exit_long: 'Long exit',
  exit_short: 'Short exit',
}

export function ruleLabel(rule: string): string {
  return RULES[rule] ?? rule.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

export function firedCount(signals: RunSignals): number {
  return Object.values(signals.fired ?? {}).reduce((total, rules) => total + rules.length, 0)
}
