/**
 * One instrument as of the selected world: candlestick chart with indicator overlays written in the strategy
 * expression language, quote panel, key figures and headlines.
 */
import { useMemo, useState, type FormEvent } from 'react'
import { Link, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { DEFAULT_RANGES, PriceChart, TimeSeriesChart, type Candle, type OverlaySeries } from '@/charts'
import { isApiError } from '@/lib/api'
import { formatCompact, formatNumber, formatPercent, formatPrice } from '@/lib/format'
import { useLocalSetting, useSession } from '@/lib/hooks'
import { useKept } from '@/lib/kept'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, Change, CloseIcon, DropdownMenu, EmptyState, ErrorState, Field, IconButton, Input, KeyValueList, PageHeader, PlusIcon, RefreshFailed, Skeleton, SkeletonText, Time, keepPlace, useToast, type KeyValueItem } from '@/ui'

import { humanizeCode, type Bars, type Fundamentals, type IndicatorResult, type Quote } from '../trade/types'
import { useBars, useFundamentals, useIndicators, useInstrument, useIntraday, useNews, useQuote, useWatchlistMutations, useWatchlists, type IndicatorExpression } from './api'

/** The most daily bars the server gives for one chart. */
const MAX_BARS = 5000
/** Bars to load for a chart range (daily bars; the chart windows them itself). */
const BARS_FOR_RANGE: Record<string, number> = { '1M': 400, '3M': 400, '6M': 400, '1Y': 400, '5Y': 1400, ALL: MAX_BARS }
const RANGES = DEFAULT_RANGES.map((range) => (range.key === 'ALL' ? { ...range, title: `All available data, at most ${formatNumber(MAX_BARS, { decimals: 0 })} bars` } : range))
const MAX_INDICATORS = 4
const DEFAULT_INDICATORS: IndicatorExpression[] = [
  { name: 'SMA 20', expr: 'sma(close, 20)' },
  { name: 'SMA 50', expr: 'sma(close, 50)' },
]
const PRESETS: IndicatorExpression[] = [
  { name: 'SMA 20', expr: 'sma(close, 20)' },
  { name: 'SMA 50', expr: 'sma(close, 50)' },
  { name: 'SMA 200', expr: 'sma(close, 200)' },
  { name: 'EMA 21', expr: 'ema(close, 21)' },
  { name: 'RSI 14', expr: 'rsi(close, 14)' },
]

function isExpressionList(value: unknown): value is IndicatorExpression[] {
  return Array.isArray(value) && value.length <= MAX_INDICATORS && value.every((item) => typeof item === 'object' && item !== null && typeof (item as IndicatorExpression).name === 'string' && typeof (item as IndicatorExpression).expr === 'string')
}

/**
 * True when a line stays near the price, so it may share the price axis. Anything else (an oscillator such as
 * RSI) gets a chart of its own: a second axis on the price chart is never used.
 */
export function onPriceScale(points: readonly { time: number; value: number }[], closeByTime: ReadonlyMap<number, number>): boolean {
  const distances: number[] = []
  for (const point of points) {
    const close = closeByTime.get(point.time)
    if (close !== undefined && close !== 0) distances.push(Math.abs(point.value / close - 1))
  }
  if (distances.length === 0) return false
  distances.sort((x, y) => x - y)
  return (distances[Math.floor(distances.length / 2)] as number) < 0.35
}

/** Each indicator under a name of its own: expressions can begin alike, and the legend tells the lines apart by name only. */
function withOwnNames(expressions: readonly IndicatorExpression[]): IndicatorExpression[] {
  const named: IndicatorExpression[] = []
  for (const item of expressions) {
    let name = item.name
    for (let number = 2; named.some((other) => other.name.toLowerCase() === name.toLowerCase()); number += 1) name = `${item.name.slice(0, 28)} (${number})`
    named.push({ ...item, name })
  }
  return named
}

function IndicatorEditor({ expressions, results, error, onChange }: { expressions: readonly IndicatorExpression[]; results: readonly IndicatorResult[] | undefined; error: unknown; onChange: (next: IndicatorExpression[]) => void }) {
  const [name, setName] = useState('')
  const [expr, setExpr] = useState('')
  const full = expressions.length >= MAX_INDICATORS
  const duplicate = expressions.some((item) => item.name.toLowerCase() === name.trim().toLowerCase())
  const add = (event: FormEvent) => {
    event.preventDefault()
    const text = expr.trim()
    if (!text || full || duplicate) return
    onChange(withOwnNames([...expressions, { name: name.trim() || text.slice(0, 32), expr: text }]))
    setName('')
    setExpr('')
  }
  const available = PRESETS.filter((preset) => !expressions.some((item) => item.expr === preset.expr))
  return (
    <Card
      title="Indicators"
      description="Expressions in the strategy language, evaluated by the server as of this world's clock."
      actions={
        <DropdownMenu
          trigger={
            <Button size="sm" leftIcon={<PlusIcon size={14} />} disabled={full || available.length === 0}>
              Add preset
            </Button>
          }
          items={available.map((preset) => ({ label: preset.name, hint: preset.expr, onSelect: () => onChange(withOwnNames([...expressions, preset])) }))}
        />
      }
    >
      <div className="flex flex-col gap-3">
        {expressions.length === 0 ? <p className="text-sm text-muted">No indicators. Add a preset or write an expression such as <code>sma(close, 20)</code>.</p> : null}
        <ul className="flex flex-col gap-1.5">
          {expressions.map((item) => {
            const result = results?.find((candidate) => candidate.name === item.name)
            return (
              <li key={item.name} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-sm">
                <span className="min-w-0 font-medium wrap-anywhere">{item.name}</span>
                <code className="rounded-sm bg-surface-2 px-1 text-xs break-all">{item.expr}</code>
                <IconButton ref={keepPlace} size="sm" label={`Remove indicator ${item.name}`} icon={<CloseIcon size={14} />} onClick={() => onChange(expressions.filter((other) => other.name !== item.name))} className="ml-auto" />
                {result && !result.ok ? (
                  <span role="alert" className="w-full text-xs text-danger">
                    {result.error?.message ?? 'This expression could not be evaluated.'}
                    {typeof result.error?.position === 'number' ? ` (at character ${result.error.position + 1})` : ''}
                  </span>
                ) : null}
                {result?.ok && result.type !== 'series' ? <span className="w-full text-xs text-muted">This expression gives a {result.type === 'bool' ? 'true / false signal' : 'single number'}, not a line: it is not drawn.</span> : null}
              </li>
            )
          })}
        </ul>
        {error ? (
          <Callout tone="danger" title="Indicators could not be evaluated">
            {isApiError(error) ? `${error.message} (${error.code})` : 'Check the connection and try again.'}
          </Callout>
        ) : null}
        <form onSubmit={add} className="grid gap-2 sm:grid-cols-[10rem_minmax(0,1fr)_auto] sm:items-end">
          <Field label="Name" labelAside="optional" error={duplicate ? 'This name is already used.' : undefined}>
            <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={32} placeholder="Fast average" disabled={full} />
          </Field>
          <Field label="Expression">
            <Input value={expr} onChange={(event) => setExpr(event.target.value)} maxLength={300} placeholder="ema(close, 10)" className="font-mono" disabled={full} spellCheck={false} autoCapitalize="off" autoCorrect="off" />
          </Field>
          <Button type="submit" disabled={full || duplicate || !expr.trim()}>
            Add indicator
          </Button>
        </form>
        {full ? <p className="text-xs text-muted">At most {MAX_INDICATORS} indicators. Remove one to add another.</p> : null}
      </div>
    </Card>
  )
}

const MARKET_STATES: Record<Quote['market_state'], string> = { regular: 'Regular session', pre: 'Pre-market', post: 'After hours', closed: 'Closed' }

function QuotePanel({ quote, loading, error, currency, replay, onRetry }: { quote: Quote | null; loading: boolean; error: unknown; currency: string | null; replay: boolean; onRetry: () => void }) {
  return (
    <Card title="Quote" actions={quote?.delayed ? <Badge tone="warning">Delayed</Badge> : undefined}>
      {loading ? <SkeletonText lines={6} /> : null}
      {error && !quote ? <ErrorState error={error} title="Could not load the quote" onRetry={onRetry} compact /> : null}
      {!loading && !error && !quote ? <EmptyState compact title="No quote in this world" description="The instrument has no price at this world's clock." /> : null}
      {quote ? (
        <KeyValueList
          items={[
            { label: 'Bid', value: <span className="tnum">{formatPrice(quote.bid, { currency })}</span> },
            { label: 'Ask', value: <span className="tnum">{formatPrice(quote.ask, { currency })}</span> },
            { label: 'Open', value: <span className="tnum">{formatPrice(quote.open, { currency })}</span> },
            { label: 'High', value: <span className="tnum">{formatPrice(quote.high, { currency })}</span> },
            { label: 'Low', value: <span className="tnum">{formatPrice(quote.low, { currency })}</span> },
            { label: 'Previous close', value: <span className="tnum">{formatPrice(quote.prev_close, { currency })}</span> },
            { label: 'Volume', value: <span className="tnum">{formatCompact(quote.volume)}</span> },
            { label: 'Session', value: MARKET_STATES[quote.market_state] },
            { label: 'As of', value: <Time value={quote.ts} world={replay} /> },
            { label: 'Source', value: humanizeCode(quote.source) },
          ]}
        />
      ) : null}
    </Card>
  )
}

const PERCENT_KEYS = new Set(['dividend_yield', 'annual_volatility', 'profit_margin', 'operating_margin', 'gross_margin', 'return_on_equity', 'return_on_assets', 'revenue_growth', 'earnings_growth', 'payout_ratio'])
const HIDDEN_KEYS = new Set(['symbol', 'name', 'description', 'synthetic', 'generator', 'kind', 'calendar', 'source', 'as_of'])
const FIGURE_LABELS: Record<string, string> = { market_cap: 'Market value', pe_ratio: 'Price / earnings', week_52_high: '52-week high', week_52_low: '52-week low' }
const MISSING_DETAILS: Record<Fundamentals['missing'][number], string> = { sector: 'sector', description: 'description', statements: 'annual statements', headlines: 'headlines' }
const LISTS = new Intl.ListFormat('en-US', { type: 'disjunction' })

/** What the page leaves out, in one sentence. */
function missingSentence(missing: Fundamentals['missing']): string {
  return `No data source that answers at the moment has the ${LISTS.format(missing.map((detail) => MISSING_DETAILS[detail]))} of this instrument.`
}

function figureValue(key: string, value: unknown): string | null {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'number') {
    if (PERCENT_KEYS.has(key)) return formatPercent(value)
    return Math.abs(value) >= 100_000 ? formatCompact(value) : formatNumber(value, { decimals: Number.isInteger(value) ? 0 : 2 })
  }
  if (typeof value === 'string') return value.length > 80 ? `${value.slice(0, 80)}…` : value
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  return null
}

function KeyFigures({ symbol, worldId }: { symbol: string; worldId: number | null }) {
  const fundamentals = useFundamentals(symbol, worldId)
  const data = fundamentals.data
  const items = useMemo<KeyValueItem[]>(() => {
    if (!data) return []
    const out: KeyValueItem[] = []
    for (const source of [data.profile, data.financials]) {
      for (const [key, value] of Object.entries(source)) {
        if (HIDDEN_KEYS.has(key)) continue
        const text = figureValue(key, value)
        if (text !== null) out.push({ label: FIGURE_LABELS[key] ?? humanizeCode(key), value: <span className="tnum break-words">{text}</span> })
      }
    }
    return out.slice(0, 24)
  }, [data])
  const description = typeof data?.profile.description === 'string' ? data.profile.description : ''
  const source = typeof data?.profile.source === 'string' ? data.profile.source : ''
  const asOf = typeof data?.profile.as_of === 'string' ? data.profile.as_of : ''
  return (
    <Card title="Key figures">
      {fundamentals.isPending ? <SkeletonText lines={5} /> : null}
      {fundamentals.error && !data ? <ErrorState error={fundamentals.error} title="Could not load the key figures" onRetry={() => void fundamentals.refetch()} compact /> : null}
      <RefreshFailed queries={[fundamentals]} />
      {data ? (
        <div className="flex flex-col gap-3">
          {description ? <p className="text-sm break-words text-muted">{description}</p> : null}
          {items.length > 0 ? <KeyValueList items={items} /> : <p className="text-sm text-muted">No figures are available for this instrument.</p>}
          {source ? (
            <p className="text-xs text-muted">
              Source: {humanizeCode(source)}
              {asOf ? (
                <>
                  , as of <Time value={asOf} />
                </>
              ) : null}
            </p>
          ) : null}
          {data.missing.length > 0 ? <p className="text-xs text-muted">{missingSentence(data.missing)}</p> : null}
          {data.withheld.map((note) => (
            <p key={note} className="text-xs text-muted">
              {note}
            </p>
          ))}
        </div>
      ) : null}
    </Card>
  )
}

function safeHttpUrl(url: string): string | null {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.toString() : null
  } catch {
    return null
  }
}

/** Headlines come from outside sources: they are shown as plain text, and links open in a new tab without a referrer. */
function Headlines({ symbol, worldId, replay }: { symbol: string; worldId: number | null; replay: boolean }) {
  const news = useNews(symbol, worldId, 10)
  const fundamentals = useFundamentals(symbol, worldId)
  // The key figures say that no source of headlines answers; an empty card would only repeat it.
  if (news.data?.length === 0 && fundamentals.data?.missing.includes('headlines')) return null
  return (
    <Card title="Headlines" description="From external sources. Not verified, not advice.">
      {news.isPending ? <SkeletonText lines={5} /> : null}
      {news.error && !news.data ? <ErrorState error={news.error} title="Could not load the headlines" onRetry={() => void news.refetch()} compact /> : null}
      <RefreshFailed queries={[news]} />
      {news.data && news.data.length === 0 ? <EmptyState compact title="No headlines" description={replay ? 'No stored headlines up to this world’s clock.' : 'No recent headlines for this symbol.'} /> : null}
      {news.data && news.data.length > 0 ? (
        <ul className="flex flex-col divide-y divide-line">
          {news.data.map((item) => {
            const url = safeHttpUrl(item.url)
            return (
              <li key={item.uid} className="py-2 first:pt-0 last:pb-0">
                {url ? (
                  <a href={url} target="_blank" rel="noopener noreferrer nofollow" className="text-sm font-medium break-words text-accent-text hover:underline">
                    {item.title}
                  </a>
                ) : (
                  <span className="text-sm font-medium break-words">{item.title}</span>
                )}
                <p className="text-xs text-muted">
                  {item.source} · <Time value={item.published_at} />
                </p>
                {item.summary ? <p className="mt-1 line-clamp-3 text-xs break-words text-muted">{item.summary}</p> : null}
              </li>
            )
          })}
        </ul>
      ) : null}
    </Card>
  )
}

/** The price line of the day. Without one there is nothing to show: the daily chart stands above it. */
function SessionChart({ symbol, worldId, currency, ready }: { symbol: string; worldId: number | null; currency: string | null; ready: boolean }) {
  const intraday = useIntraday(symbol, worldId, ready)
  const points = useMemo(() => (intraday.data?.bars ?? []).map((bar) => ({ time: bar.t, value: bar.c })), [intraday.data])
  const last = points[points.length - 1]
  if (!last) return null
  return (
    <TimeSeriesChart
      title="Latest session"
      description={
        <>
          Price by the minute up to <Time value={new Date(last.time * 1000).toISOString()} />. Source: {humanizeCode(intraday.data?.source ?? '')}
        </>
      }
      series={[{ id: 'price', name: symbol, data: points }]}
      height={200}
      formatValue={(value) => formatPrice(value, { currency })}
      refreshing={intraday.isFetching}
    />
  )
}

/** What is still to come for the daily chart, or missing in it, in one sentence. */
function historyNote(bars: Bars | undefined, pending: boolean): string {
  if (!bars) return pending ? 'Loading the price history…' : ''
  if (bars.preliminary) return bars.loading ? 'Preliminary: splits are still being checked.' : 'Preliminary: the splits could not be checked, so prices before a split may be too high.'
  if (bars.loading) return 'Loading older bars…'
  return bars.bars.length >= MAX_BARS ? `These are the latest ${formatNumber(MAX_BARS, { decimals: 0 })} bars; older ones are not shown.` : ''
}

function WatchlistMenu({ symbol }: { symbol: string }) {
  const lists = useWatchlists()
  const mutations = useWatchlistMutations()
  const toast = useToast()
  const all = lists.data ?? []
  const toggle = (id: number, name: string, present: boolean) => {
    const done = { onSuccess: () => toast.success(present ? `Removed from ${name}` : `Added to ${name}`), onError: (error: unknown) => toast.error('Could not update the watchlist', error) }
    if (present) announce(mutations.removeSymbol.mutateAsync({ id, symbol }), done)
    else announce(mutations.addSymbol.mutateAsync({ id, symbol }), done)
  }
  return (
    <DropdownMenu
      trigger={<Button leftIcon={<PlusIcon size={14} />}>Watchlist</Button>}
      items={[
        { type: 'label', label: all.length > 0 ? 'Add to or remove from' : 'No watchlist yet' },
        ...all.map((list) => {
          const present = list.items.some((item) => item.symbol === symbol)
          return { label: list.name, checked: present, onSelect: () => toggle(list.id, list.name, present) }
        }),
        { type: 'separator' as const },
        {
          label: 'New watchlist with this symbol',
          onSelect: () => announce(mutations.create.mutateAsync({ name: `Watchlist ${all.length + 1}`, symbols: [symbol] }), { onSuccess: (list) => toast.success(`Created ${list.name}`), onError: (error) => toast.error('Could not create the watchlist', error) }),
        },
      ]}
    />
  )
}

export function SymbolPage() {
  const params = useParams()
  const symbol = (params.symbol ?? '').toUpperCase()
  const { worldId, world, isReplay } = useSelection()
  const { user } = useSession()
  const [rangeKey, setRangeKey] = useKept('chart: range', '6M')
  const [stored, setStored] = useLocalSetting<IndicatorExpression[]>('markets.indicators', DEFAULT_INDICATORS, { userId: user?.id, validate: isExpressionList })
  const expressions = useMemo(() => withOwnNames(stored), [stored])
  const limit = BARS_FOR_RANGE[rangeKey] ?? 400

  const instrument = useInstrument(symbol, worldId)
  const quoteQuery = useQuote(symbol, worldId)
  const quote = quoteQuery.quote
  const bars = useBars(symbol, worldId, limit)
  const indicators = useIndicators(symbol, worldId, expressions, limit)
  // An index is a number of points, not an amount of money.
  const currency = symbol.startsWith('^') ? null : (instrument.data?.currency ?? 'USD')

  useProvidePageContext({ page: 'Symbol', symbol, worldId: worldId ?? undefined })

  const candles = useMemo<Candle[]>(() => (bars.data?.bars ?? []).map((bar) => ({ time: bar.t, open: bar.o, high: bar.h, low: bar.l, close: bar.c, volume: bar.v })), [bars.data])

  const { overlays, separate } = useMemo(() => {
    const onChart: OverlaySeries[] = []
    const off: OverlaySeries[] = []
    const data = indicators.data
    if (!data || candles.length === 0) return { overlays: onChart, separate: off }
    const closeByTime = new Map(candles.map((candle) => [candle.time as number, candle.close]))
    const days = DEFAULT_RANGES.find((range) => range.key === rangeKey)?.days
    const lastTime = candles[candles.length - 1]?.time as number
    const cutoff = days === undefined ? -Infinity : lastTime - days * 86_400
    for (const series of data.series) {
      if (!series.ok || series.type !== 'series' || !series.values) continue
      const points: { time: number; value: number }[] = []
      series.values.forEach((value, index) => {
        const time = data.t[index]
        if (typeof value === 'number' && Number.isFinite(value) && typeof time === 'number') points.push({ time, value })
      })
      if (points.length === 0) continue
      const target = onPriceScale(points, closeByTime) ? onChart : off
      // An indicator on its own chart shows the same window as the price chart.
      target.push({ id: series.name, name: series.name, data: target === off ? points.filter((point) => point.time >= cutoff) : points })
    }
    return { overlays: onChart, separate: off }
  }, [indicators.data, candles, rangeKey])

  const notFound = isApiError(instrument.error) && (instrument.error.status === 404 || instrument.error.code === 'unknown_symbol')
  if (notFound) {
    return (
      <>
        <PageHeader title={symbol} eyebrow={<Link to="/markets">Markets</Link>} />
        <Card>
          <EmptyState
            title={`${symbol} is not available in ${world?.name ?? 'this world'}`}
            description={isApiError(instrument.error) ? instrument.error.message : 'The instrument does not exist in the selected world.'}
            action={
              <Button asChild>
                <Link to="/markets">Back to markets</Link>
              </Button>
            }
          />
        </Card>
      </>
    )
  }

  const name = instrument.data?.name ?? ''
  return (
    <>
      <PageHeader
        eyebrow={<Link to="/markets">Markets</Link>}
        name={name ? `${symbol} ${name}` : symbol}
        title={
          <span className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <span>{symbol}</span>
            {name ? <span className="text-base font-normal text-muted">{name}</span> : null}
          </span>
        }
        description={
          <span className="mt-1 flex flex-wrap items-center gap-2">
            {instrument.data ? (
              <>
                {instrument.data.exchange ? <Badge>{instrument.data.exchange}</Badge> : null}
                <Badge>{humanizeCode(instrument.data.asset_class)}</Badge>
                {instrument.data.synthetic ? <Badge tone="warning">Synthetic data</Badge> : null}
                {!instrument.data.tradable ? <Badge tone={instrument.data.asset_class === 'index' ? 'neutral' : 'danger'}>Not tradable</Badge> : null}
              </>
            ) : null}
          </span>
        }
        actions={
          <>
            <WatchlistMenu symbol={symbol} />
            {instrument.data?.tradable === false ? null : (
              <Button asChild variant="primary">
                <Link to={`/trade?symbol=${encodeURIComponent(symbol)}`}>Trade {symbol}</Link>
              </Button>
            )}
          </>
        }
      />

      <div className="mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-1" aria-live="polite">
        {quoteQuery.isPending ? (
          <>
            <Skeleton className="h-9 w-32" />
            <span className="text-sm text-muted">Loading the price…</span>
          </>
        ) : quote ? (
          <>
            <span className="tnum text-3xl font-semibold">{formatPrice(quote.price, { currency })}</span>
            {currency ? <Change value={quote.change} kind="money" currency={currency} /> : <Change value={quote.change} kind="number" />}
            <span className="text-sm">
              (<Change value={quote.change_pct} kind="percent" noArrow />)
            </span>
            <span className="text-xs text-muted">
              as of <Time value={quote.ts} world={isReplay} />
            </span>
          </>
        ) : (
          <span className="text-sm text-muted">No price at this world&apos;s clock.</span>
        )}
      </div>

      <RefreshFailed queries={[instrument, quoteQuery, bars, indicators]} className="mb-4" />
      <div className="grid items-start gap-4 page-xl:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="flex min-w-0 flex-col gap-4">
          <PriceChart
            key={`${worldId} ${symbol}`}
            title={`${symbol} price`}
            description={
              <>
                Daily bars{isReplay ? ' up to the simulated time' : ''}
                {bars.data?.preliminary ? '.' : ', adjusted for splits.'} <span role="status">{historyNote(bars.data, bars.isPending)}</span>
              </>
            }
            candles={candles}
            overlays={overlays}
            ranges={RANGES}
            range={rangeKey}
            onRangeChange={(range) => setRangeKey(range.key)}
            loading={bars.isPending}
            refreshing={bars.isFetching && !bars.isPending && !bars.data?.loading}
            error={bars.error ?? undefined}
            onRetry={() => void bars.refetch()}
            emptyState={<EmptyState compact title="No price history" description="There are no bars for this instrument up to this world's clock." />}
          />
          <SessionChart symbol={symbol} worldId={worldId} currency={currency} ready={!bars.isPending && !(bars.data?.preliminary && bars.data.loading)} />
          {separate.map((series) => (
            <TimeSeriesChart
              key={series.id}
              title={series.name}
              description="On its own scale: this indicator does not share the price axis."
              series={[{ id: series.id, name: series.name, data: series.data }]}
              height={160}
              formatValue={(value) => formatNumber(value, { decimals: 2 })}
            />
          ))}
          <IndicatorEditor expressions={expressions} results={indicators.data?.series} error={indicators.data ? null : indicators.error} onChange={(next) => setStored(next)} />
        </div>
        <div className="flex min-w-0 flex-col gap-4">
          <QuotePanel quote={quote} loading={quoteQuery.isPending} error={quoteQuery.error} currency={currency} replay={isReplay} onRetry={() => void quoteQuery.refetch()} />
          <KeyFigures symbol={symbol} worldId={worldId} />
          <Headlines symbol={symbol} worldId={worldId} replay={isReplay} />
        </div>
      </div>
    </>
  )
}
