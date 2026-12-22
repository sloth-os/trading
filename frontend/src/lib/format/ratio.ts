/**
 * Ratios of daily returns (volatility, Sharpe, Sortino, beta and others) of a short history. The server leaves
 * them out below this many returns; the client says why instead of showing a bare dash.
 */
export const MIN_RATIO_RETURNS = 20

/** Why a ratio is missing for a history of `returns` daily returns; `null` when the history is long enough. */
export function shortHistoryReason(returns: number | null | undefined): string | null {
  if (returns === null || returns === undefined || returns >= MIN_RATIO_RETURNS) return null
  return `Given from ${MIN_RATIO_RETURNS} daily returns on; there ${returns === 1 ? 'is 1' : `are ${returns}`} so far.`
}

/** Ratios of closed trades (win rate, profit factor, payoff ratio) need this many of them. */
export const MIN_RATIO_TRADES = 20

/** Why a ratio of `closed` trades is not given; `null` when there are enough of them. */
export function fewTradesReason(closed: number | null | undefined, noun = 'closed trades'): string | null {
  if (closed === null || closed === undefined || closed >= MIN_RATIO_TRADES) return null
  return `Given from ${MIN_RATIO_TRADES} ${noun} on; there ${closed === 1 ? 'is 1' : `are ${closed}`} so far.`
}

/** For places that do not know how many returns there were. */
export const MISSING_RATIO_REASON = `Not defined: no variation, or fewer than ${MIN_RATIO_RETURNS} daily returns.`
