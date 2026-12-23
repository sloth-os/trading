/** The sections of a backtest result: metric tiles, equity, drawdown, monthly returns, trades, contribution, warnings. */
import { useMemo, useState } from 'react'

import { BarList, HeatmapGrid, PriceChart, TimeSeriesChart, type Candle } from '@/charts'
import { fewTradesReason, formatDate, formatMoney, formatNumber, formatPercent, formatQty } from '@/lib/format'
import { Badge, Callout, Card, Change, DataTable, EmptyState, KeyValueList, NotGiven, Select, StatTile, Tooltip, type Column, type SortState } from '@/ui'

import { useSymbolBars } from './api'
import { DIRECTIONAL, formatMetric, HEADLINE_METRICS, METRIC_GROUPS, metricOf, tooShortFor, type MetricDefinition } from './metrics'
import { closeCandles, dayOf, drawdownSeries, equitySeries, exitReasonLabel, monthlyGrid, MONTHS, overlaySeries, splitWarnings, tradeMarkers } from './result'
import type { BacktestTrade, EquityColumns, Metrics, MonthlyRow, SymbolResult, SymbolSeries } from './types'

/* ---- Metrics ---- */

/** The metric's name; its definition appears on hover and on keyboard focus. */
export function MetricLabel({ metric }: { metric: MetricDefinition }) {
  if (!metric.definition) return <>{metric.label}</>
  return (
    <Tooltip content={metric.definition}>
      <button type="button" className="cursor-help rounded-sm text-left underline decoration-dotted underline-offset-2 focus-visible:outline-2 focus-visible:outline-accent" aria-label={`${metric.label}: ${metric.definition}`}>
        {metric.label}
      </button>
    </Tooltip>
  )
}

function MetricValue({ metric, metrics, currency }: { metric: MetricDefinition; metrics: Metrics; currency: string }) {
  const value = metrics[metric.key]
  const reason = tooShortFor(metric.key, metrics)
  if (reason !== null || value === null || value === undefined || !Number.isFinite(value)) return <NotGiven reason={reason} />
  if (DIRECTIONAL.has(metric.key)) return <Change value={value} kind={metric.kind === 'signed-money' ? 'money' : 'percent'} currency={currency} />
  return <>{formatMetric(metric.kind, value, currency)}</>
}

export function MetricTiles({ metrics, currency = 'USD' }: { metrics: Metrics; currency?: string }) {
  return (
    <section aria-label="Key metrics" className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {HEADLINE_METRICS.map((key) => {
          const metric = metricOf(key)
          return <StatTile key={key} label={<MetricLabel metric={metric} />} value={<MetricValue metric={metric} metrics={metrics} currency={currency} />} hint={tooShortFor(key, metrics)} />
        })}
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        {METRIC_GROUPS.map((group) => (
          <Card key={group.id} title={group.title}>
            <KeyValueList
              layout="grid"
              items={group.keys.map((key) => {
                const metric = metricOf(key)
                return { label: <MetricLabel metric={metric} />, value: <MetricValue metric={metric} metrics={metrics} currency={currency} /> }
              })}
            />
          </Card>
        ))}
      </div>
    </section>
  )
}

/* ---- Equity and drawdown ---- */

export interface CurveProps {
  equity: EquityColumns | null | undefined
  benchmark: string | null
  loading?: boolean
  error?: unknown
  onRetry?: () => void
}

export function EquitySection({ equity, benchmark, loading, error, onRetry }: CurveProps) {
  const series = useMemo(() => (equity ? equitySeries(equity, benchmark) : []), [equity, benchmark])
  return (
    <TimeSeriesChart
      title="Equity versus benchmark"
      description="Both lines start at 100 and share one axis, so they compare growth over the test."
      series={series}
      baseline={100}
      formatValue={(value) => formatNumber(value, { decimals: 1 })}
      height={300}
      loading={loading}
      error={error}
      onRetry={onRetry}
      emptyState={<EmptyState compact title="No equity curve" description="The run stored no equity points." />}
    />
  )
}

export function DrawdownSection({ equity, loading, error, onRetry }: Omit<CurveProps, 'benchmark'>) {
  const series = useMemo(() => (equity ? drawdownSeries(equity) : []), [equity])
  return (
    <TimeSeriesChart
      title="Drawdown"
      description="Decline of equity from its highest point so far. Zero means a new high."
      series={series}
      baseline={0}
      formatValue={(value) => formatPercent(value, { decimals: 1 })}
      height={200}
      loading={loading}
      error={error}
      onRetry={onRetry}
      emptyState={<EmptyState compact title="No drawdown data" />}
    />
  )
}

/* ---- Monthly returns ---- */

export function MonthlySection({ rows, loading, error, onRetry }: { rows: readonly MonthlyRow[] | null | undefined; loading?: boolean; error?: unknown; onRetry?: () => void }) {
  const grid = useMemo(() => monthlyGrid(rows ?? []), [rows])
  return (
    <div className="flex flex-col gap-2">
      <HeatmapGrid
        title="Monthly returns"
        description="Return of each calendar month. The colour scale is centred on zero."
        variant="diverging"
        rows={grid.rows}
        columns={MONTHS}
        values={grid.values}
        rowLabel="Year"
        columnLabel="Month"
        valueLabel="Monthly return"
        formatValue={(value) => formatPercent(value, { decimals: 1, sign: 'always' })}
        loading={loading}
        error={error}
        onRetry={onRetry}
        emptyState={<EmptyState compact title="No monthly returns" description="The test is shorter than a month." />}
      />
      {grid.totals.length > 0 ? (
        <dl aria-label="Returns by year" className="flex flex-wrap gap-x-5 gap-y-1 px-1 text-sm">
          {grid.totals.map((item) => (
            <div key={item.year} className="flex items-baseline gap-1.5">
              <dt className="text-muted">{item.year}</dt>
              <dd>
                <Change value={item.total} kind="percent" />
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
    </div>
  )
}

/* ---- Trades ---- */

const TRADES_PER_PAGE = 25

export function TradesTable({ trades, currency = 'USD', loading, error, onRetry, onSelectSymbol }: { trades: readonly BacktestTrade[] | null | undefined; currency?: string; loading?: boolean; error?: unknown; onRetry?: () => void; onSelectSymbol?: (symbol: string) => void }) {
  const [sort, setSort] = useState<SortState | null>({ columnId: 'entry', direction: 'asc' })
  const [page, setPage] = useState(0)
  const columns: Column<BacktestTrade>[] = [
    {
      id: 'symbol',
      header: 'Symbol',
      nowrap: true,
      sortValue: (row) => row.symbol,
      cell: (row) =>
        onSelectSymbol ? (
          <button type="button" className="font-mono font-medium text-accent-text hover:underline focus-visible:outline-2 focus-visible:outline-accent" onClick={() => onSelectSymbol(row.symbol)} aria-label={`Show ${row.symbol} on the price chart`}>
            {row.symbol}
          </button>
        ) : (
          <span className="font-mono">{row.symbol}</span>
        ),
      narrow: (row) => (row.side === 'short' ? 'Short' : 'Long'),
    },
    { id: 'side', header: 'Side', cell: (row) => (row.side === 'short' ? 'Short' : 'Long'), hideBelow: 'md' },
    { id: 'entry', header: 'Entry', nowrap: true, sortValue: (row) => row.entry_t, cell: (row) => <span className="tnum">{formatDate(dayOf(row.entry_t))}</span>, narrow: (row) => (row.open || row.exit_t === null ? 'Still open' : `to ${formatDate(dayOf(row.exit_t))}`) },
    { id: 'entry_price', header: 'Entry price', align: 'right', hideBelow: 'md', cell: (row) => formatMoney(row.entry_price, { currency }) },
    {
      id: 'exit',
      header: 'Exit',
      nowrap: true,
      hideBelow: 'md',
      sortValue: (row) => row.exit_t ?? Number.MAX_SAFE_INTEGER,
      cell: (row) => (row.open || row.exit_t === null ? <Badge tone="info">Open</Badge> : <span className="tnum">{formatDate(dayOf(row.exit_t))}</span>),
    },
    { id: 'exit_price', header: 'Exit price', align: 'right', hideBelow: 'md', cell: (row) => (row.exit_price === null ? '—' : formatMoney(row.exit_price, { currency })) },
    { id: 'qty', header: 'Quantity', align: 'right', hideBelow: 'xl', cell: (row) => formatQty(row.qty, { maxDecimals: 4 }) },
    { id: 'pnl', header: 'Profit / loss', align: 'right', sortValue: (row) => row.pnl, cell: (row) => <Change value={row.pnl} kind="money" currency={currency} />, narrow: (row) => <Change value={row.return} kind="percent" noArrow /> },
    { id: 'return', header: 'Return', align: 'right', hideBelow: 'md', sortValue: (row) => row.return, cell: (row) => <Change value={row.return} kind="percent" noArrow /> },
    { id: 'bars', header: 'Bars held', align: 'right', hideBelow: 'xl', sortValue: (row) => row.bars_held, cell: (row) => formatNumber(row.bars_held, { decimals: 0 }) },
    { id: 'reason', header: 'Exit reason', hideBelow: 'xl', sortValue: (row) => row.exit_reason, cell: (row) => (row.open ? 'Still open' : exitReasonLabel(row.exit_reason)) },
  ]
  const sorted = useMemo(() => {
    const rows = [...(trades ?? [])]
    const column = sort ? columns.find((item) => item.id === sort.columnId) : undefined
    const read = column?.sortValue
    if (!sort || !read) return rows
    const direction = sort.direction === 'asc' ? 1 : -1
    return rows.sort((a, b) => {
      const left = read(a) ?? 0
      const right = read(b) ?? 0
      return (left < right ? -1 : left > right ? 1 : 0) * direction
    })
    // The column list is rebuilt each render but its sort accessors never change.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [trades, sort])
  const pages = Math.max(1, Math.ceil(sorted.length / TRADES_PER_PAGE))
  const current = Math.min(page, pages - 1)
  const visible = sorted.slice(current * TRADES_PER_PAGE, (current + 1) * TRADES_PER_PAGE)
  return (
    <DataTable
      caption="Trades"
      phoneBelow={45}
      columns={columns}
      rows={trades ? visible : undefined}
      rowKey={(row, index) => `${row.symbol}-${row.entry_t}-${index}`}
      loading={loading}
      error={error}
      onRetry={onRetry}
      sort={sort}
      onSortChange={(next) => {
        setSort(next)
        setPage(0)
      }}
      dense
      empty={<EmptyState compact title="No trades" description="The rules never triggered an entry in this period. Check the entry rule, the period and the warm-up of the indicators." />}
      pagination={sorted.length > TRADES_PER_PAGE ? { hasPrevious: current > 0, hasNext: current < pages - 1, onPrevious: () => setPage(current - 1), onNext: () => setPage(current + 1), page: current + 1, count: visible.length } : undefined}
    />
  )
}

export interface TradesSectionProps {
  trades: readonly BacktestTrade[] | null | undefined
  series: Record<string, SymbolSeries> | null | undefined
  /** First and last day of the test, for loading the candles. */
  start: string | null
  end: string | null
  /** The test ran on generated prices while the server serves real ones: chart the prices stored with the result. */
  syntheticPrices?: boolean
  currency?: string
  loading?: boolean
  error?: unknown
  onRetry?: () => void
}

/** The trade list beside the price chart of one symbol with its fills marked and the plotted indicators. */
export function TradesSection({ trades, series, start, end, syntheticPrices = false, currency = 'USD', loading, error, onRetry }: TradesSectionProps) {
  const symbols = useMemo(() => Object.keys(series ?? {}), [series])
  const [chosen, setChosen] = useState<string | null>(null)
  const symbol = chosen !== null && symbols.includes(chosen) ? chosen : (symbols[0] ?? null)
  const stored = symbol && series ? series[symbol] : undefined
  const bars = useSymbolBars(symbol, start, end, !loading && !syntheticPrices && symbol !== null)
  const candles = useMemo<Candle[]>(() => {
    const loaded = (bars.data ?? []).map((bar) => ({ time: typeof bar.t === 'number' ? dayOf(bar.t) : String(bar.t).slice(0, 10), open: bar.o, high: bar.h, low: bar.l, close: bar.c, volume: bar.v }))
    // Without bars (the symbol is gone, the provider is down) the stored closes still draw the price.
    return loaded.length > 0 ? loaded : closeCandles(stored)
  }, [bars.data, stored])
  const markers = useMemo(() => tradeMarkers(stored), [stored])
  const overlays = useMemo(() => overlaySeries(stored), [stored])
  return (
    <section aria-label="Trades" className="flex flex-col gap-4">
      {symbols.length > 0 || loading ? (
        <PriceChart
          title={symbol ? `${symbol} with trades` : 'Price with trades'}
          description={
            <span className="flex flex-wrap items-center gap-3">
              <span>B marks a buy fill, S a sell fill. Lines are the indicators the strategy plots.</span>
              {symbols.length > 1 ? (
                <span className="w-40">
                  <Select aria-label="Symbol on the price chart" controlSize="sm" value={symbol ?? ''} onValueChange={setChosen} options={symbols.map((item) => ({ value: item, label: item }))} />
                </span>
              ) : null}
            </span>
          }
          candles={candles}
          overlays={overlays}
          markers={markers}
          ranges={[]}
          showVolume={false}
          height={340}
          loading={loading || (bars.isLoading && candles.length === 0)}
        />
      ) : null}
      <Card title="Trades" description="Round trips: every entry with the exit that closed it." flush>
        <TradesTable trades={trades} currency={currency} loading={loading} error={error} onRetry={onRetry} onSelectSymbol={symbols.length > 1 ? setChosen : undefined} />
      </Card>
    </section>
  )
}

/* ---- Contribution per symbol ---- */

export function ContributionSection({ rows, currency = 'USD', loading, error, onRetry }: { rows: readonly SymbolResult[] | null | undefined; currency?: string; loading?: boolean; error?: unknown; onRetry?: () => void }) {
  const sorted = useMemo(() => [...(rows ?? [])].sort((a, b) => b.contribution - a.contribution), [rows])
  const columns: Column<SymbolResult>[] = [
    { id: 'symbol', header: 'Symbol', nowrap: true, cell: (row) => <span className="font-mono">{row.symbol}</span> },
    { id: 'trades', header: 'Trades', align: 'right', cell: (row) => formatNumber(row.trades, { decimals: 0 }) },
    { id: 'win', header: 'Win rate', align: 'right', cell: (row) => (row.win_rate === null || fewTradesReason(row.trades) ? <NotGiven reason={fewTradesReason(row.trades)} /> : formatPercent(row.win_rate, { decimals: 0 })) },
    { id: 'pnl', header: 'Profit / loss', align: 'right', cell: (row) => <Change value={row.pnl} kind="money" currency={currency} /> },
    { id: 'realized', header: 'Realized', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.realized_pnl} kind="money" currency={currency} noArrow /> },
    { id: 'unrealized', header: 'Unrealized', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.unrealized_pnl} kind="money" currency={currency} noArrow /> },
    { id: 'dividends', header: 'Dividends', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.dividends, { currency }) },
    { id: 'fees', header: 'Fees', align: 'right', hideBelow: 'lg', cell: (row) => formatMoney(row.fees, { currency }) },
  ]
  return (
    <Card title="Contribution per symbol" description="Each symbol’s profit or loss as a share of the starting capital.">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
        <BarList
          caption="Contribution to the total return per symbol"
          signed
          labelHeader="Symbol"
          valueHeader="Contribution"
          items={sorted.map((row) => ({ id: row.symbol, label: <span className="font-mono">{row.symbol}</span>, value: row.contribution }))}
          formatValue={(value) => formatPercent(value, { sign: 'always' })}
          loading={loading}
          error={error}
          onRetry={onRetry}
          emptyState={<EmptyState compact title="No symbol traded" />}
        />
        <DataTable caption="Statistics per symbol" columns={columns} rows={rows ? sorted : undefined} rowKey={(row) => row.symbol} loading={loading} dense empty={<EmptyState compact title="No symbol traded" />} />
      </div>
    </Card>
  )
}

/* ---- Warnings ---- */

export function WarningsSection({ warnings }: { warnings: readonly string[] | null | undefined }) {
  const split = splitWarnings(warnings)
  return (
    <section aria-label="Warnings" className="flex flex-col gap-2">
      {split.warnings.length > 0 ? (
        <Callout tone="warning" title={split.warnings.length === 1 ? 'One thing to keep in mind' : `${split.warnings.length} things to keep in mind`}>
          <ul className="mt-1 list-disc space-y-1 pl-4">
            {split.warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </Callout>
      ) : null}
      <Callout tone="info" title="Survivorship bias">
        {split.survivorship}
      </Callout>
    </section>
  )
}
