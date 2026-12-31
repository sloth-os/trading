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

/** What is wrong with a target in percent. A price can rise by more than 100%, but it cannot fall that far. */
function targetError(side: OrderSide, text: string): string | undefined {
  if (side === 'buy') return dec.cmp(text.trim(), '1000') > 0 ? 'The take-profit percentage must be at most 1,000.' : undefined
  return percentInRange(text) ? undefined : 'The take-profit percentage of a sale must be below 100.'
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
    if (hasTakeProfit) {
      if (!positive(state.takeProfit)) errors.takeProfit = 'Enter a take-profit greater than zero.'
      else if (state.takeProfitMode === 'pct') {
        const error = targetError(state.side, state.takeProfit)
        if (error) errors.takeProfit = error
      }
    }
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

/** Plain words for every reason to refuse an order (`RejectReason` of the simulator): what is wrong and what to do. */
export const REJECT_HINTS: Record<string, string> = {
  account_closed: 'The account is closed. Choose or create another one.',
  world_finished: 'The time of this world has come to its end. Choose or create another world.',
  too_many_open_orders: 'The account has as many working orders as it may have. Cancel one of them first.',
  not_tradable: 'This instrument can only be watched, like every index. Choose a share, a fund or a coin.',
  no_market_data: 'This instrument has no price in this world at present. Choose another one.',
  currency_mismatch: 'This instrument is quoted in another currency than that of the account. Choose another one.',
  invalid_order: 'Bracket exits cannot be combined with “Reduce only” or with a trailing stop order. Do without one of the two.',
  invalid_quantity: 'The size must be greater than zero, and a quantity can have at most 6 decimals (8 for a coin).',
  fractional_not_allowed: 'Enter a whole quantity: this account or instrument does not allow fractions.',
  invalid_price: 'A price of the order is missing or does not fit. For a purchase the take-profit must be above the entry price and the stop-loss below it, for a sale the other way round.',
  invalid_time_in_force: 'This time in force is for market and limit orders only. Choose “Day” or “Until canceled”.',
  liquidity_guard: 'With this order, and the ones that still wait, the position would be too large for this instrument’s usual volume, or it is a share below 1.00. An order that only reduces a position is always possible.',
  insufficient_position: 'You can sell what the account holds and other sell orders do not cover yet. Selling more is a short sale, which needs a margin account with short selling enabled.',
  not_shortable: 'This instrument cannot be sold short. You can sell what the account holds and other sell orders do not cover yet.',
  shorting_disabled: 'Selling more than the account holds is a short sale, which needs a margin account with short selling enabled.',
  insufficient_buying_power: 'The account does not have enough buying power for this order. Reduce the size, or cancel a working order that reserves money.',
  insufficient_funds: 'The account does not have enough cash for this order. Reduce the size.',
  nothing_to_reduce: 'There is no position that this order could reduce. To open or enlarge one, turn off “Reduce only”.',
  margin_call_reduce_only: 'The account is in a margin call. Until it ends, only orders that reduce a position are accepted.',
  notional_too_small: 'The amount is too small for any quantity. Enter a larger one.',
  duplicate_client_order_id: 'This order has already been placed. The order list shows it.',
  competition_not_started: 'The competition has not started yet. Orders are accepted from its start.',
  competition_ended: 'The competition is over, or you have left it. Its accounts no longer trade.',
  competition_symbol_not_allowed: 'This competition is played with other instruments. Its page lists the allowed symbols.',
  competition_position_too_large: 'With this order, and the ones that still wait, the position would be larger than the rules of the competition allow. An order that only reduces a position is always possible.',
  competition_price_too_low: 'The price is below the lowest one at which the rules of the competition let you buy or sell short. A position you hold can still be sold.',
  competition_automation_not_allowed: 'The rules of this competition do not allow orders from bots or AI agents.',
  leaderboard_symbol_not_allowed: 'The account is on the public leaderboard, where generated instruments are not traded beside real prices. A position you hold can still be sold. Otherwise choose another instrument, or an account that is not public.',
  split_pending: 'The instrument was split, and the account still shows the number of units from before. Try again in a moment, when the split is booked. You can cancel open orders meanwhile.',
}

/** Plain words for the reasons in the timeline of an order: why its stop was triggered, why it ended, or who placed it. */
export const EVENT_REASONS: Record<string, string> = {
  stop: 'The price reached the stop.',
  stop_gap: 'The first price of the session was beyond the stop.',
  stop_limit: 'The price reached the stop.',
  stop_limit_gap: 'The first price of the session was beyond the stop.',
  stop_limit_triggered: 'The price reached the stop. The order now waits for its limit price.',
  trailing_stop: 'The price reached the trailing stop.',
  trailing_gap: 'The first price of the session was beyond the trailing stop.',
  user: 'On request.',
  oco: 'The other exit of the bracket was filled.',
  position_closed: 'The position was closed.',
  parent_unfilled: 'The entry order did not fill.',
  parent_canceled: 'The entry order was canceled.',
  parent_expired: 'The entry order expired.',
  expired: 'Its time in force ended.',
  not_marketable: 'It could not be filled at once.',
  ioc_remainder: 'The rest could not be filled at once.',
  fok_not_fillable: 'It could not be filled completely.',
  no_liquidity: 'Too little was traded in the market.',
  notional_too_small: 'The amount was too small for any quantity.',
  nothing_to_reduce: 'There was no position left to reduce.',
  insufficient_position: 'The account did not hold enough to sell.',
  insufficient_funds: 'The account could not pay for all of it.',
  split: 'After a stock split less than one share of it was left.',
  margin_liquidation: 'The simulator reduces positions to end a margin call.',
  margin_restored: 'The margin call has ended.',
  account_closed: 'The account was closed.',
  automation_stopped: 'The bot or agent that placed it was stopped.',
  competition_ended: 'The competition ended.',
  competition_left: 'The account left the competition.',
}
