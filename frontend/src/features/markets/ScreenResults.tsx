/** The answer of a screen: the passing symbols, what was left out and why. */
import { useState } from 'react'
import { Link } from 'react-router'

import { formatPrice } from '@/lib/format'
import { Button, Callout, Card, Change, DataTable, EmptyState, PlusIcon, Spinner, Time, type Column } from '@/ui'

import { AddToWatchlistDialog } from './AddToWatchlistDialog'
import { formatValue, type ScreenResult, type ScreenRow, type SkippedSymbol } from './screen'

const SKIPPED_COLUMNS: Column<SkippedSymbol>[] = [
  { id: 'symbol', header: 'Symbol', nowrap: true, sortValue: (row) => row.symbol, cell: (row) => <span className="font-medium">{row.symbol}</span> },
  { id: 'reason', header: 'Why it was left out', sortValue: (row) => row.message, cell: (row) => <span className="text-muted">{row.message}</span> },
]

function plural(count: number, one: string): string {
  return `${count} ${count === 1 ? one : `${one}s`}`
}

function rowColumns(result: ScreenResult): Column<ScreenRow>[] {
  const ranked = result.expressions.find((item) => item.role === 'rank')
  const extra = result.expressions.filter((item) => item.role === 'column')
  return [
    {
      id: 'symbol',
      header: 'Symbol',
      nowrap: true,
      sortValue: (row) => row.symbol,
      cell: (row) => (
        <Link to={`/markets/${encodeURIComponent(row.symbol)}`} className="font-medium text-accent-text hover:underline">
          {row.symbol}
        </Link>
      ),
    },
    { id: 'name', header: 'Name', hideBelow: 'md', sortValue: (row) => row.name, cell: (row) => <span className="text-muted">{row.name}</span> },
    { id: 'close', header: 'Close', align: 'right', sortValue: (row) => row.close, cell: (row) => formatPrice(row.close) },
    { id: 'change', header: 'Change', align: 'right', sortValue: (row) => row.change_pct, cell: (row) => <Change value={row.change_pct} kind="percent" /> },
    ...(ranked ? [{ id: 'rank', header: <span title={ranked.expr}>Rank</span>, headerLabel: 'Rank', align: 'right' as const, sortValue: (row: ScreenRow) => row.rank, cell: (row: ScreenRow) => formatValue(row.rank) }] : []),
    ...extra.map(
      (column, index): Column<ScreenRow> => ({
        id: `value-${index}`,
        header: <span title={column.expr}>{column.label}</span>,
        headerLabel: column.label,
        align: 'right',
        sortValue: (row) => row.values[index],
        cell: (row) => formatValue(row.values[index]),
      }),
    ),
    { id: 'bar', header: 'Bar of', align: 'right', hideBelow: 'lg', nowrap: true, sortValue: (row) => row.bar_date, cell: (row) => <span className="text-muted">{row.bar_date}</span> },
  ]
}

export function ScreenResults({ result, refreshing }: { result: ScreenResult; refreshing: boolean }) {
  const [saving, setSaving] = useState<readonly string[] | null>(null)
  const invalid = result.expressions.some((item) => item.role !== 'column' && !item.ok)
  if (invalid) {
    return (
      <Callout tone="danger" title="The screen did not run">
        An expression could not be understood. The message is shown below its field.
      </Callout>
    )
  }
  const filtered = result.expressions.some((item) => item.role === 'filter')
  const rank = result.expressions.find((item) => item.role === 'rank')
  return (
    <>
      {result.loading > 0 ? (
        <Callout tone="info" title={`Loading the history of ${plural(result.loading, 'symbol')}`}>
          <span className="flex items-center gap-2" role="status">
            <Spinner size={14} /> The result completes itself as the data arrives.
          </span>
        </Callout>
      ) : null}
      <Card
        flush
        title="Result"
        description={
          <>
            {filtered ? `${result.passed} of ${plural(result.evaluated, 'symbol')} passed` : plural(result.evaluated, 'symbol')} in {result.universe}
            {result.rows.length < result.passed ? `, the first ${result.rows.length} are shown` : ''}. As of <Time value={result.as_of_ts} />
            {rank ? (
              <>
                , ranked by <code>{rank.expr}</code>
              </>
            ) : null}
            {result.sources.length > 0 ? `. Data: ${result.sources.join(', ')}` : ''}.
          </>
        }
        actions={
          <Button size="sm" leftIcon={<PlusIcon size={14} />} disabled={result.rows.length === 0} onClick={() => setSaving(result.rows.map((row) => row.symbol))}>
            Add all to a watchlist
          </Button>
        }
      >
        <DataTable
          caption="Screen result"
          columns={rowColumns(result)}
          rows={result.rows}
          rowKey={(row) => row.symbol}
          rowActions={(row) => [{ label: 'Add to a watchlist', icon: <PlusIcon size={14} />, onSelect: () => setSaving([row.symbol]) }]}
          refreshing={refreshing}
          dense
          empty={
            result.evaluated === 0 ? (
              <EmptyState compact title={result.loading > 0 ? 'No history has arrived yet' : 'No symbol could be evaluated'} description={result.loading > 0 ? undefined : 'The list below says why. Try a shorter look-back or another universe.'} />
            ) : (
              <EmptyState compact title="No symbol passed the filter" description="Loosen the condition or screen a larger universe." />
            )
          }
        />
      </Card>
      {result.skipped.length > 0 ? (
        <Card flush>
          <details>
            <summary className="cursor-pointer px-4 py-3 text-sm font-medium">{plural(result.skipped.length, 'symbol')} left out</summary>
            <div className="border-t border-line">
              <DataTable caption="Symbols left out" columns={SKIPPED_COLUMNS} rows={result.skipped} rowKey={(row) => row.symbol} dense />
            </div>
          </details>
        </Card>
      ) : null}
      {saving ? <AddToWatchlistDialog symbols={saving} onClose={() => setSaving(null)} /> : null}
    </>
  )
}
