/** What the price did after one analysis, beside the benchmark, once the sessions are over. */
import { Link } from 'react-router'

import { formatDate, formatNumber } from '@/lib/format'
import { Badge, Card, Change, DataTable, NotGiven, type Column } from '@/ui'

import type { Outcome } from './api'
import { ratingOf } from './signal'

const REASONS: Record<Exclude<Outcome['status'], 'done' | 'open'>, string> = {
  no_price: 'No price came: the symbol was no longer traded, or the source has nothing on it.',
  other_prices: 'Cannot be compared: this installation has changed between real and generated prices since.',
  world_gone: 'The replay ended or was deleted before this day.',
}

/** Whether the price went the way the rating said; null for "hold", which names no direction. */
export function wasRight(rating: string, change: number): boolean | null {
  const { direction } = ratingOf(rating)
  if (direction === 'flat') return null
  return direction === 'up' ? change > 0 : change < 0
}

function Verdict({ rating, change }: { rating: string; change: number }) {
  const right = wasRight(rating, change)
  if (right === null) return <NotGiven reason="“Hold” names no direction." />
  return right ? <Badge tone="success">Right</Badge> : <Badge tone="warning">Wrong</Badge>
}

export function OutcomesCard({ outcomes, rating, symbol }: { outcomes: readonly Outcome[]; rating: string; symbol: string }) {
  const measured = (row: Outcome, value: number | null) => (row.status === 'done' && value !== null ? <Change value={value} kind="percent" /> : <NotGiven reason={row.status === 'done' ? 'There is nothing to compare with.' : 'Not measured.'} />)
  const benchmark = outcomes.find((row) => row.benchmark_symbol !== '')?.benchmark_symbol
  const columns: Column<Outcome>[] = [
    {
      id: 'after',
      header: 'After',
      cell: (row) => (
        <>
          <span className="whitespace-nowrap">{row.sessions} sessions</span>
          {row.status === 'open' && row.exit_day ? <p className="text-xs text-muted">Due after the close of {formatDate(row.exit_day)}</p> : null}
          {row.status !== 'open' && row.status !== 'done' ? <p className="text-xs text-muted">{REASONS[row.status]}</p> : null}
        </>
      ),
    },
    { id: 'from', header: 'First open', hideBelow: 'md', cell: (row) => (row.status === 'done' && row.entry_day ? <span className="tnum text-xs">{`${formatNumber(row.entry_price, { decimals: 2 })} on ${formatDate(row.entry_day)}`}</span> : <NotGiven />) },
    { id: 'to', header: 'Last close', hideBelow: 'md', cell: (row) => (row.status === 'done' && row.exit_day ? <span className="tnum text-xs">{`${formatNumber(row.exit_price, { decimals: 2 })} on ${formatDate(row.exit_day)}`}</span> : <NotGiven />) },
    { id: 'return', header: symbol, align: 'right', cell: (row) => measured(row, row.symbol_return) },
    { id: 'benchmark', header: benchmark ?? 'Benchmark', align: 'right', cell: (row) => measured(row, row.benchmark_return) },
    { id: 'right', header: 'Direction', align: 'right', cell: (row) => (row.status === 'done' && row.symbol_return !== null ? <Verdict rating={rating} change={row.symbol_return} /> : <NotGiven reason="Not measured." />) },
  ]
  return (
    <Card
      title="What happened afterwards"
      description="Returns from the open of the next session, the first price one could have acted on, with dividends. One case proves nothing: the scorecard has all of them."
      actions={
        <Link to="/ai/analyst/scorecard" className="text-sm text-accent-text hover:underline">
          Scorecard
        </Link>
      }
      flush
    >
      <DataTable caption={`Returns after the analysis of ${symbol}`} columns={columns} rows={outcomes} rowKey={(row) => row.sessions} dense />
    </Card>
  )
}
