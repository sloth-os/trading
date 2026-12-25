/** Types of backtests: aliases of the generated schemas and the shape of the result parts. */
import type { components } from '@/lib/api/schema'

type Schemas = components['schemas']

export type Backtest = Schemas['BacktestOut']
/** The page of one backtest also gets the tries so far; the answer to a new run does not have them yet. */
export type BacktestDetail = Backtest & { tries?: Schemas['TriesOut'] | null }
export type Artifacts = Schemas['ArtifactsOut']
export type BacktestConfig = Schemas['BacktestConfig']
export type RunStatus = Backtest['status']

export const ACTIVE_STATUSES: readonly RunStatus[] = ['queued', 'running']

export function isActive(status: RunStatus): boolean {
  return status === 'queued' || status === 'running'
}

/** Performance figures of a finished run. Analytics are plain numbers; a figure that is undefined is null. */
export type Metrics = Partial<Record<string, number | null>>

export interface EquityColumns {
  t: number[]
  equity: (number | null)[]
  cash?: (number | null)[]
  exposure?: (number | null)[]
  drawdown: (number | null)[]
  benchmark?: (number | null)[]
}

export interface BacktestTrade {
  symbol: string
  side: 'long' | 'short' | (string & {})
  entry_t: number
  exit_t: number | null
  entry_price: number
  exit_price: number | null
  qty: number
  pnl: number
  return: number
  bars_held: number
  exit_reason: string
  commission?: number
  open?: boolean
}

/** An order of the log: `reason` is the code of a refusal or a cancellation. */
export interface BacktestOrder {
  id: number
  symbol: string
  side: string
  status: string
  tag?: string
  reason?: string
}

export interface SymbolResult {
  symbol: string
  trades: number
  wins?: number
  win_rate: number | null
  pnl: number
  realized_pnl?: number
  unrealized_pnl?: number
  dividends?: number
  fees?: number
  /** P&L as a fraction of the starting capital. */
  contribution: number
}

export interface MonthlyRow {
  year: number
  months: (number | null)[]
  total: number | null
}

export interface SeriesMarker {
  t: number
  side: string
  price: number
  qty: number
  tag: string
}

export interface SymbolSeries {
  t: number[]
  close: (number | null)[]
  indicators?: Record<string, (number | null)[]>
  markers?: SeriesMarker[]
}
