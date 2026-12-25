/** Types of the quant workbench: aliases of the generated API schemas and the shape of a strategy spec. */
import type { components } from '@/lib/api/schema'

type Schemas = components['schemas']

export type Issue = Schemas['IssueOut']
export type Validation = Schemas['ValidationOut']
export type Reference = Schemas['ReferenceOut']
export type Template = Schemas['TemplateOut']
export type Strategy = Schemas['StrategyOut']
export type SavedStrategy = Schemas['StrategySavedOut']
export type StrategyVersion = Schemas['StrategyVersionOut']
export type GalleryStrategy = Schemas['GalleryStrategyOut']
export type StrategyPatch = Schemas['StrategyPatch']
export type Visibility = Strategy['visibility']

export interface ParamSpec {
  /** Null while the field of the form is empty: the validator asks for a number. */
  value: number | null
  type?: 'int' | 'float'
  min?: number | null
  max?: number | null
  step?: number | null
  description?: string
}

export interface IndicatorDef {
  expr: string
  symbol?: string | null
}

export type SignalKey = 'long_entry' | 'long_exit' | 'short_entry' | 'short_exit' | 'rank_by'
export type SignalRules = Partial<Record<SignalKey, string | null>>

export type SizingMethod = 'percent_equity' | 'fixed_notional' | 'fixed_qty' | 'risk_based'
export interface Sizing {
  method?: SizingMethod
  value?: number
  risk_pct?: number | null
  max_positions?: number
  max_position_pct?: number | null
}

export type RiskKey = 'stop_loss_pct' | 'take_profit_pct' | 'trailing_stop_pct' | 'atr_stop_multiple' | 'atr_period' | 'max_holding_bars' | 'max_drawdown_stop_pct'
export type Risk = Partial<Record<RiskKey, number | null>>

export interface Rebalance {
  schedule?: 'daily' | 'weekly' | 'monthly' | 'quarterly' | 'every_n_bars'
  every_n_bars?: number | null
  filter?: string | null
  rank_by?: string | null
  rank_order?: 'desc' | 'asc'
  top_n?: number | null
  weighting?: 'equal' | 'inverse_volatility' | 'score' | 'fixed'
  weights?: Record<string, number> | null
  vol_window?: number
  max_weight?: number
  cash_buffer?: number
  drift_threshold?: number
  fallback_symbol?: string | null
}

/**
 * A strategy spec (schema version 1) as the editor reads it. Every block is optional here because the
 * JSON view lets the user write anything; the server's validator is the authority on what is valid.
 */
export interface StrategySpec {
  schema_version?: number
  name?: string
  description?: string
  mode?: 'signals' | 'rebalance'
  timeframe?: string
  universe?: string[]
  params?: Record<string, ParamSpec>
  indicators?: Record<string, string | IndicatorDef>
  signals?: SignalRules | null
  sizing?: Sizing
  risk?: Risk
  rebalance?: Rebalance | null
  plots?: string[]
  [key: string]: unknown
}

/** One function of the expression language, from `GET /quant/reference`. */
export interface CatalogFunction {
  name: string
  group: string
  signature: string
  description: string
  returns: string
  warmup?: string
  params?: { name: string; kind: string; description: string; optional?: boolean }[]
}

export interface Language {
  syntax: string[]
  fields: { name: string; description: string }[]
  groups: string[]
  functions: CatalogFunction[]
}

/** The API's pagination envelope as generated (the cursor may be absent on the last page). */
export interface Paged<T> {
  items: T[]
  next_cursor?: string | null
}
