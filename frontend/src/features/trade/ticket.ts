/** The order ticket's state, its validation and the request it builds. Pure functions: no React, no fetch. */
import { dec, tryDecimal } from '@/lib/format'

import type { OrderRequest, OrderSide, OrderType, TimeInForce } from './types'

export type SizeMode = 'qty' | 'notional'
export type TrailMode = 'percent' | 'amount'
export type TakeProfitMode = 'price' | 'pct'
export type StopLossMode = 'price' | 'pct' | 'trail_pct' | 'trail_amount'

export interface TicketState {
  symbol: string
  side: OrderSide
  type: OrderType
  sizeMode: SizeMode
  qty: string
  notional: string
  limitPrice: string
  stopPrice: string
  trailMode: TrailMode
  trailValue: string
  tif: TimeInForce
  reduceOnly: boolean
  bracket: boolean
  takeProfitMode: TakeProfitMode
  takeProfit: string
  stopLossMode: StopLossMode
  stopLoss: string
  note: string
}

export const EMPTY_TICKET: TicketState = {
  symbol: '',
  side: 'buy',
  type: 'market',
  sizeMode: 'qty',
  qty: '',
  notional: '',
  limitPrice: '',
  stopPrice: '',
  trailMode: 'percent',
  trailValue: '',
  tif: 'day',
  reduceOnly: false,
  bracket: false,
  takeProfitMode: 'pct',
  takeProfit: '',
  stopLossMode: 'pct',
  stopLoss: '',
  note: '',
}

export type TicketField = 'symbol' | 'qty' | 'notional' | 'limitPrice' | 'stopPrice' | 'trailValue' | 'tif' | 'takeProfit' | 'stopLoss' | 'bracket'
export type TicketErrors = Partial<Record<TicketField, string>>

export const needsLimit = (type: OrderType) => type === 'limit' || type === 'stop_limit'
export const needsStop = (type: OrderType) => type === 'stop' || type === 'stop_limit'
/** Immediate-or-cancel and fill-or-kill exist for market and limit orders only. */
export const allowsImmediate = (type: OrderType) => type === 'market' || type === 'limit'
/** An amount of money instead of a quantity: market orders only. */
export const allowsNotional = (type: OrderType) => type === 'market'

/** Keep the ticket consistent when one field changes (order type rules). */
export function normalizeTicket(state: TicketState): TicketState {
  let next = state
  if (!allowsNotional(next.type) && next.sizeMode === 'notional') next = { ...next, sizeMode: 'qty' }
  if (!allowsImmediate(next.type) && (next.tif === 'ioc' || next.tif === 'fok')) next = { ...next, tif: 'day' }
  return next
}

function positive(text: string): boolean {
  const value = tryDecimal(text.trim())
  return value !== null && dec.sign(value) > 0
}

function percentInRange(text: string): boolean {
  return positive(text) && dec.cmp(text.trim(), '100') < 0
}

/** `"5"` (percent) → `"0.05"` (the API's fraction), exactly. */
export function percentToFraction(text: string): string {
  const value = dec.div(text.trim(), '100', 10)
  return value ? dec.toPlainString(dec.stripZeros(value)) : ''
}

export function validateTicket(state: TicketState): TicketErrors {
  const errors: TicketErrors = {}
  if (!state.symbol.trim()) errors.symbol = 'Choose a symbol.'
  if (state.sizeMode === 'qty') {
    if (!state.qty.trim()) errors.qty = 'Enter a quantity.'
    else if (!positive(state.qty)) errors.qty = 'The quantity must be greater than zero.'
  } else if (!allowsNotional(state.type)) {
    errors.notional = 'An amount can only be used with a market order.'
  } else if (!state.notional.trim()) {
    errors.notional = 'Enter an amount.'
  } else if (!positive(state.notional)) {
    errors.notional = 'The amount must be greater than zero.'
  }
  if (needsLimit(state.type) && !positive(state.limitPrice)) errors.limitPrice = 'Enter a limit price greater than zero.'
  if (needsStop(state.type) && !positive(state.stopPrice)) errors.stopPrice = 'Enter a stop price greater than zero.'
  if (state.type === 'trailing_stop') {
    if (!positive(state.trailValue)) errors.trailValue = state.trailMode === 'percent' ? 'Enter a trail percentage greater than zero.' : 'Enter a trail amount greater than zero.'
    else if (state.trailMode === 'percent' && !percentInRange(state.trailValue)) errors.trailValue = 'The trail percentage must be below 100.'
  }
  if ((state.tif === 'ioc' || state.tif === 'fok') && !allowsImmediate(state.type)) errors.tif = 'This time in force is available for market and limit orders only.'
  if (state.bracket) {
    const hasTakeProfit = state.takeProfit.trim() !== ''
    const hasStopLoss = state.stopLoss.trim() !== ''
    if (!hasTakeProfit && !hasStopLoss) errors.bracket = 'Add a take-profit or a stop-loss, or turn the bracket off.'
    if (hasTakeProfit && !(state.takeProfitMode === 'pct' ? positive(state.takeProfit) : positive(state.takeProfit))) errors.takeProfit = 'Enter a take-profit greater than zero.'
    if (hasStopLoss) {
      const isPercent = state.stopLossMode === 'pct' || state.stopLossMode === 'trail_pct'
      if (!positive(state.stopLoss)) errors.stopLoss = 'Enter a stop-loss greater than zero.'
      else if (isPercent && !percentInRange(state.stopLoss)) errors.stopLoss = 'The stop-loss percentage must be below 100.'
    }
  }
  return errors
}

export function isTicketValid(state: TicketState): boolean {
  return Object.keys(validateTicket(state)).length === 0
}

const clean = (text: string) => dec.toPlainString(dec.decimal(text.trim()))

/** The request body of a valid ticket. Call only when `validateTicket` found nothing. */
export function buildOrderRequest(state: TicketState, clientOrderId?: string): OrderRequest {
  const request: OrderRequest = {
    symbol: state.symbol.trim().toUpperCase(),
    side: state.side,
    type: state.type,
    tif: state.tif,
    reduce_only: state.reduceOnly,
    note: state.note.trim(),
  }
  if (state.sizeMode === 'notional' && allowsNotional(state.type)) request.notional = clean(state.notional)
  else request.qty = clean(state.qty)
  if (needsLimit(state.type)) request.limit_price = clean(state.limitPrice)
  if (needsStop(state.type)) request.stop_price = clean(state.stopPrice)
  if (state.type === 'trailing_stop') {
    if (state.trailMode === 'percent') request.trail_percent = percentToFraction(state.trailValue)
    else request.trail_amount = clean(state.trailValue)
  }
  if (state.bracket) {
    const bracket: NonNullable<OrderRequest['bracket']> = {}
    if (state.takeProfit.trim()) bracket.take_profit = state.takeProfitMode === 'pct' ? { pct: percentToFraction(state.takeProfit) } : { price: clean(state.takeProfit) }
    if (state.stopLoss.trim()) {
      if (state.stopLossMode === 'price') bracket.stop_loss = { price: clean(state.stopLoss) }
      else if (state.stopLossMode === 'pct') bracket.stop_loss = { pct: percentToFraction(state.stopLoss) }
      else if (state.stopLossMode === 'trail_pct') bracket.trailing_stop = { percent: percentToFraction(state.stopLoss) }
      else bracket.trailing_stop = { amount: clean(state.stopLoss) }
    }
    request.bracket = bracket
  }
  if (clientOrderId) request.client_order_id = clientOrderId
  return request
}

/** Plain words for the machine-readable reject reasons of the simulator. Unknown codes are humanized. */
export const REJECT_HINTS: Record<string, string> = {
  insufficient_buying_power: 'The account does not have enough buying power for this order.',
  market_closed: 'The market is closed for this instrument.',
  not_shortable: 'This sale would open a short position, which this account or instrument does not allow.',
  fractional_not_allowed: 'Fractional quantities are not allowed for this account or instrument.',
  liquidity_guard: 'The order is too large for this instrument’s usual volume, or its price is below 1.00.',
  unknown_symbol: 'This symbol does not exist in the selected world.',
  invalid_price: 'A price of the order is missing or not valid.',
  no_position: 'There is no position to reduce.',
  competition_not_started: 'The competition has not started yet. Orders are accepted from its start.',
  competition_ended: 'The competition is over, or you have left it. Its accounts no longer trade.',
  competition_symbol_not_allowed: 'This competition is played with other instruments. Its page lists the allowed symbols.',
  competition_position_too_large: 'With this order, and the ones that still wait, the position would be larger than the rules of the competition allow. An order that only reduces a position is always possible.',
  competition_price_too_low: 'The price is below the lowest one at which the rules of the competition let you buy or sell short. A position you hold can still be sold.',
  competition_automation_not_allowed: 'The rules of this competition do not allow orders from bots or AI agents.',
}
