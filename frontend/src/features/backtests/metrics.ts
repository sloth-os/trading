/** The metrics of a backtest: labels, definitions (shown on hover) and how each value is written. */
import { EMPTY, formatMoney, formatNumber, formatPercent, fewTradesReason, shortHistoryReason } from '@/lib/format'

import type { Metrics } from './types'

export type MetricKind = 'percent' | 'signed-percent' | 'ratio' | 'count' | 'money' | 'signed-money' | 'days' | 'bars' | 'probability' | 'turnover'

export interface MetricDefinition {
  key: string
  label: string
  /** What the number means and how it is computed. */
  definition: string
  kind: MetricKind
}

const define = (key: string, label: string, kind: MetricKind, definition: string): MetricDefinition => ({ key, label, kind, definition })

export const METRICS: Record<string, MetricDefinition> = Object.fromEntries(
  [
    define('total_return', 'Total return', 'signed-percent', 'Final equity divided by starting equity, minus one.'),
    define('cagr', 'CAGR', 'signed-percent', 'Compound annual growth rate: (final ÷ starting equity) raised to 365.25 ÷ days, minus one. For a period of less than a year it is a projection.'),
    define('volatility', 'Volatility', 'percent', 'Standard deviation of daily returns, annualized by the square root of the periods per year.'),
    define('sharpe', 'Sharpe ratio', 'ratio', 'Mean daily return above the risk-free rate divided by the standard deviation of daily returns, annualized.'),
    define('sortino', 'Sortino ratio', 'ratio', 'Like Sharpe, but divided by downside deviation only: losses count as risk, gains do not.'),
    define('max_drawdown', 'Max drawdown', 'signed-percent', 'The deepest decline of equity from a peak to a later trough.'),
    define('max_drawdown_days', 'Longest drawdown', 'days', 'The longest time equity stayed below an earlier peak.'),
    define('calmar', 'Calmar ratio', 'ratio', 'CAGR divided by the absolute value of the maximum drawdown.'),
    define('trades', 'Trades', 'count', 'Closed round trips. Fewer than 30 is weak evidence.'),
    define('win_rate', 'Win rate', 'percent', 'Share of closed trades that made money.'),
    define('avg_win', 'Average win', 'signed-money', 'Mean profit of the winning trades.'),
    define('avg_loss', 'Average loss', 'signed-money', 'Mean loss of the losing trades.'),
    define('payoff_ratio', 'Payoff ratio', 'ratio', 'Average win divided by the absolute average loss.'),
    define('profit_factor', 'Profit factor', 'ratio', 'Sum of profits divided by the sum of losses. Above 1 the strategy made money.'),
    define('expectancy', 'Expectancy', 'signed-money', 'Average profit or loss per trade.'),
    define('avg_bars_held', 'Average holding', 'bars', 'Mean number of bars a position was held.'),
    define('best_trade', 'Best trade', 'signed-percent', 'Return of the most profitable trade.'),
    define('worst_trade', 'Worst trade', 'signed-percent', 'Return of the least profitable trade.'),
    define('exposure', 'Exposure', 'percent', 'Mean gross position value divided by equity: how much of the capital was at work.'),
    define('turnover', 'Turnover', 'turnover', 'Traded value per year, purchases and sales added up, divided by average equity. Funds publish the smaller of the two, about half of it.'),
    define('fees', 'Fees', 'money', 'Commissions paid over the test.'),
    define('dividends', 'Dividends', 'money', 'Cash dividends received over the test.'),
    define('financing', 'Financing', 'money', 'Margin interest and borrow fees paid over the test.'),
    define('benchmark_return', 'Benchmark return', 'signed-percent', 'Total return of buying and holding the benchmark with dividends reinvested over the same period.'),
    define('excess_return', 'Excess return', 'signed-percent', 'Total return of the strategy minus the total return of the benchmark.'),
    define('beta', 'Beta', 'ratio', 'Sensitivity of the strategy’s daily returns to the benchmark’s: 1 moves with it, 0 is independent.'),
    define('alpha', 'Alpha', 'signed-percent', 'Annualized return not explained by the benchmark exposure (beta).'),
    define('correlation', 'Correlation', 'ratio', 'Correlation of daily returns with the benchmark, from −1 to 1.'),
    define('tracking_error', 'Tracking error', 'percent', 'Annualized standard deviation of the difference between strategy and benchmark returns.'),
    define('information_ratio', 'Information ratio', 'ratio', 'Annualized excess return over the benchmark divided by the tracking error.'),
    define('psr', 'Probabilistic Sharpe', 'probability', 'Probability that the true Sharpe ratio is above zero, given the length of the test and the skew and tails of its returns.'),
    define('deflated_sharpe', 'Deflated Sharpe', 'probability', 'Probabilistic Sharpe corrected for the number of parameter sets tried. Below 95 % the result is not clearly better than luck.'),
    define('end_equity', 'Final equity', 'money', 'Account equity at the end of the test.'),
  ].map((metric) => [metric.key, metric]),
)

export function metricOf(key: string): MetricDefinition {
  return METRICS[key] ?? { key, label: key.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()), definition: '', kind: 'ratio' }
}

/** A metric as text. Signed kinds always carry their sign; pair them with an arrow where they mean gain or loss. */
export function formatMetric(kind: MetricKind, value: number | null | undefined, currency = 'USD'): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return EMPTY
  switch (kind) {
    case 'percent':
    case 'probability':
      return formatPercent(value, { decimals: kind === 'probability' ? 1 : 2 })
    case 'signed-percent':
      return formatPercent(value, { sign: 'always' })
    case 'ratio':
      return formatNumber(value, { decimals: 2 })
    case 'count':
      return formatNumber(value, { decimals: 0 })
    case 'money':
      return formatMoney(value, { currency })
    case 'signed-money':
      return formatMoney(value, { currency, sign: 'always' })
    case 'days':
      return `${formatNumber(value, { decimals: 0 })} days`
    case 'bars':
      return `${formatNumber(value, { decimals: 1 })} bars`
    case 'turnover':
      return `${formatNumber(value, { decimals: 2 })}× per year`
  }
}

export interface MetricGroup {
  id: string
  title: string
  keys: readonly string[]
}

/** The headline tiles, then the detail groups under them. */
export const HEADLINE_METRICS: readonly string[] = ['total_return', 'cagr', 'sharpe', 'sortino', 'max_drawdown', 'volatility', 'win_rate', 'trades']

export const METRIC_GROUPS: readonly MetricGroup[] = [
  { id: 'risk', title: 'Return and risk', keys: ['end_equity', 'calmar', 'max_drawdown_days', 'exposure', 'turnover', 'fees', 'dividends', 'financing'] },
  { id: 'trades', title: 'Trade statistics', keys: ['profit_factor', 'payoff_ratio', 'expectancy', 'avg_win', 'avg_loss', 'avg_bars_held', 'best_trade', 'worst_trade'] },
  { id: 'benchmark', title: 'Versus benchmark', keys: ['benchmark_return', 'excess_return', 'alpha', 'beta', 'correlation', 'tracking_error', 'information_ratio'] },
  { id: 'confidence', title: 'Statistical confidence', keys: ['psr', 'deflated_sharpe'] },
]

/** Metrics that are gains or losses: shown with an arrow as well as a sign. */
export const DIRECTIONAL = new Set(['total_return', 'cagr', 'excess_return', 'alpha', 'benchmark_return', 'best_trade', 'worst_trade', 'expectancy', 'avg_win', 'avg_loss', 'max_drawdown'])

/** Metrics of the distribution of daily returns: missing when the test is too short for them. */
const RATIOS_OF_RETURNS = new Set(['volatility', 'sharpe', 'sortino', 'calmar', 'alpha', 'beta', 'correlation', 'tracking_error', 'information_ratio', 'psr', 'deflated_sharpe'])

/** Ratios of closed trades: missing when there are too few of them. */
const RATIOS_OF_TRADES = new Set(['win_rate', 'payoff_ratio', 'profit_factor'])

/**
 * Why a metric is not given: the test is too short (the first bar has no return) or has too few closed trades.
 * This decides also for reports from before the server left such figures out.
 */
export function tooShortFor(key: string, metrics: Metrics): string | null {
  if (RATIOS_OF_TRADES.has(key)) return fewTradesReason(metrics.trades)
  return RATIOS_OF_RETURNS.has(key) && typeof metrics.bars === 'number' ? shortHistoryReason(Math.max(0, metrics.bars - 1)) : null
}

export function hasMetrics(metrics: Metrics | null | undefined): boolean {
  return Boolean(metrics) && Object.keys(metrics as object).length > 0
}
