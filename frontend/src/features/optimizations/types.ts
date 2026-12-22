/** Types of optimizations: aliases of the generated schemas and the shape of the stored summary. */
import type { components } from '@/lib/api/schema'

type Schemas = components['schemas']

export type Optimization = Schemas['OptimizationOut']
export type OptimizationDetail = Schemas['OptimizationDetailOut']
export type OptimizationConfig = Schemas['OptimizationConfig']
export type OptimizationPlan = Schemas['OptimizationPlanOut']
export type WalkForwardReport = Schemas['WalkForwardReportOut']
export type WalkForwardWindow = Schemas['WalkForwardWindowOut']
export type Objective = NonNullable<OptimizationConfig['objective']>

/** Statistics of one parameter set over one part of the window. */
export interface SampleStats {
  total_return?: number | null
  cagr?: number | null
  volatility?: number | null
  sharpe?: number | null
  sortino?: number | null
  calmar?: number | null
  profit_factor?: number | null
  max_drawdown?: number | null
  trades?: number | null
  win_rate?: number | null
}

export interface Trial {
  params: Record<string, number>
  /** The objective on the in-sample part; null when the run failed. */
  objective: number | null
  /** False when the set made fewer trades than the minimum. */
  eligible: boolean
  in_sample: SampleStats | null
  out_of_sample?: SampleStats | null
  error?: string | null
}

export interface Surface {
  x: string
  y: string
  xs: number[]
  ys: number[]
  /** `z[y][x]`: the objective at each pair. */
  z: (number | null)[][]
}

/** The key figures of a walk-forward analysis (returns are fractions). */
export interface WalkForwardFigures {
  windows: number
  trials_per_window: number
  train_bars: number
  test_bars: number
  anchored: boolean
  unused_bars: number
  /** Yearly return of the test parts divided by that of the training parts; null when training lost money. */
  efficiency: number | null
  /** 1 = every window chose the same parameters, 0 = they jumped across their whole range each time. */
  stability: number | null
  in_sample_annual_return: number | null
  out_of_sample_annual_return: number | null
  total_return: number | null
  benchmark_return: number | null
  sharpe: number | null
  max_drawdown: number
  trades: number
}

export interface OptimizationSummary {
  objective?: Objective
  method?: 'grid' | 'random'
  grid_size?: number
  ranges?: Record<string, number[]>
  top?: Trial[]
  best_params?: Record<string, number> | null
  in_sample?: [string, string] | null
  out_of_sample?: [string, string] | null
  benchmark_returns?: { in_sample?: number | null; out_of_sample?: number | null } | null
  deflated_sharpe?: number | null
  surface?: Surface | null
  walk_forward?: WalkForwardFigures
  warnings?: string[]
}

export const OBJECTIVES: Record<Objective, string> = {
  sharpe: 'Sharpe ratio',
  sortino: 'Sortino ratio',
  cagr: 'CAGR',
  calmar: 'Calmar ratio',
  total_return: 'Total return',
  profit_factor: 'Profit factor',
}

export function objectiveLabel(objective: string | undefined): string {
  return OBJECTIVES[objective as Objective] ?? 'Objective'
}

export function isPercentObjective(objective: string | undefined): boolean {
  return objective === 'cagr' || objective === 'total_return'
}
