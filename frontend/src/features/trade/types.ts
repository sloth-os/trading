/**
 * Named aliases of the generated simulator and market schemas, shared by the dashboard, markets, trade and
 * simulator features.
 */
import type { components } from '@/lib/api/schema'

type Schemas = components['schemas']

export type World = Schemas['WorldOut']
export type WorldCreate = Schemas['WorldCreateIn']
export type Scenario = Schemas['ScenarioOut']
export type StepResult = Schemas['StepOut']

export type Account = Schemas['AccountOut']
export type AccountDetail = Schemas['AccountDetailOut']
/** Set while an account trades at another kind of prices than the server has now. */
export type Standstill = Schemas['StandstillOut']
export type AccountCreate = Schemas['AccountCreateIn']
export type AccountUpdate = Schemas['AccountUpdateIn']
export type Position = Schemas['PositionOut']
export type EquityCurve = Schemas['EquityCurveOut']
export type EquityPoint = Schemas['EquityPointOut']
export type Performance = Schemas['PerformanceOut']
export type Metrics = Schemas['MetricsOut']
export type Leaderboard = Schemas['LeaderboardOut']
export type LeaderboardEntry = Schemas['LeaderboardEntryOut']

export type Competition = Schemas['CompetitionOut']
export type CompetitionCreate = Schemas['CompetitionCreateIn']
export type CompetitionUpdate = Schemas['CompetitionUpdateIn']
export type CompetitionStandings = Schemas['CompetitionStandingsOut']
export type CompetitionStanding = Schemas['CompetitionStandingOut']

export type Order = Schemas['OrderOut']
export type OrderLeg = Schemas['OrderLegOut']
export type OrderDetail = Schemas['OrderDetailOut']
export type OrderEvent = Schemas['OrderEventOut']
export type OrderRequest = Schemas['OrderIn']
export type OrderReplace = Schemas['OrderReplaceIn']
export type OrderPreview = Schemas['OrderPreviewOut']
export type OrderRemark = OrderPreview['remarks'][number]
export type Habits = Schemas['HabitsOut']
export type Fill = Schemas['FillOut']
export type LedgerEntry = Schemas['LedgerEntryOut']
export type RoundTrip = Schemas['TradeOut']

export type Quote = Schemas['QuoteOut']
export type Quotes = Schemas['QuotesOut']
export type Bar = Schemas['BarOut']
export type Bars = Schemas['BarsOut']
export type Instrument = Schemas['InstrumentOut']
export type Indicators = Schemas['IndicatorsOut']
export type IndicatorResult = Schemas['IndicatorOut']
export type News = Schemas['NewsOut']
export type Fundamentals = Schemas['FundamentalsOut']
export type Overview = Schemas['OverviewOut']
export type Mover = Schemas['MoverOut']
export type MarketClock = Schemas['ClockOut']
export type Watchlist = Schemas['WatchlistOut']

export type OrderSide = Order['side']
export type OrderType = Order['type']
export type OrderStatus = Order['status']
export type TimeInForce = Order['tif']
export type EquityRange = '1d' | '1w' | '1m' | '3m' | '6m' | 'ytd' | '1y' | 'all'
export type LeaderboardPeriod = Leaderboard['period']

export interface Page<T> {
  items: T[]
  next_cursor?: string | null
}

/** The live world's id (shared by all users). */
export const LIVE_WORLD_ID = 1

export const ORDER_TYPE_LABELS: Record<OrderType, string> = {
  market: 'Market',
  limit: 'Limit',
  stop: 'Stop',
  stop_limit: 'Stop limit',
  trailing_stop: 'Trailing stop',
}

export const TIF_LABELS: Record<TimeInForce, string> = {
  day: 'Day',
  gtc: 'Until canceled',
  ioc: 'Immediate or cancel',
  fok: 'Fill or kill',
}

export const STATUS_LABELS: Record<OrderStatus, string> = {
  held: 'Held',
  new: 'Working',
  partially_filled: 'Partially filled',
  filled: 'Filled',
  canceled: 'Canceled',
  expired: 'Expired',
  rejected: 'Rejected',
}

export const WORKING_STATUSES: readonly OrderStatus[] = ['held', 'new', 'partially_filled']

export function isWorking(order: { status: OrderStatus }): boolean {
  return WORKING_STATUSES.includes(order.status)
}

/** `insufficient_buying_power` → `Insufficient buying power`. */
export function humanizeCode(code: string): string {
  const text = code.replaceAll('_', ' ').trim()
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : ''
}
