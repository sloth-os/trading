/** The data mode of the server and the health of each market data source. */
import { useMeta } from '@/app/meta'
import { formatNumber } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, EmptyState, ErrorState, KeyValueList, RefreshIcon, SkeletonText, Time, useConfirm, useToast, type KeyValueItem, type Tone } from '@/ui'

import { useMarketPrices, useMarketSources, useRealPrices, useResetMarketSource, type MarketSource } from './api'

const MODE_TEXT: Record<string, { label: string; description: string }> = {
  connecting: { label: 'Connecting', description: 'The server has just started and waits for the first answer of its sources. Trading, bots and jobs begin after that.' },
  synthetic: { label: 'Synthetic', description: 'Prices, bars and news are generated on this server; the numbers are not real market data.' },
  live: { label: 'Live', description: 'Delayed public market data is fetched from the configured sources, with fallbacks when one fails.' },
  hybrid: { label: 'Live with synthetic fallback', description: 'For demonstrations: public sources are tried first; generated data fills in for symbols that none of them has.' },
}

const CAPABILITY_LABEL: Record<string, string> = {
  quotes: 'Quotes',
  daily_bars: 'Daily bars',
  intraday_bars: 'Intraday bars',
  lookup: 'Symbol lookup',
  search: 'Search',
  universe: 'Listings',
  profile: 'Profiles',
  financials: 'Financials',
  dividends: 'Dividends',
  splits: 'Splits',
  news: 'News',
  rates: 'Interest rates',
}

function label(key: string): string {
  const text = key.replace(/_/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** One word for the health of a source. */
export function sourceHealth(source: MarketSource, now: number = Date.now()): { tone: Tone; text: string } {
  if (!source.enabled) return { tone: 'neutral', text: 'Disabled' }
  if (source.cooldown_until && Date.parse(source.cooldown_until) > now) return { tone: 'danger', text: 'Paused' }
  const ok = source.last_ok_at ? Date.parse(source.last_ok_at) : null
  const failed = source.last_error_at ? Date.parse(source.last_error_at) : null
  if (failed !== null && (ok === null || failed > ok)) return { tone: 'warning', text: 'Last request failed' }
  return ok === null ? { tone: 'neutral', text: 'Not used yet' } : { tone: 'success', text: 'Healthy' }
}

function when(value: string | null) {
  return value ? <Time value={value} format="relative" /> : <span className="text-muted">Never</span>
}

function sourceDetails(source: MarketSource): KeyValueItem[] {
  if (!source.enabled) return [{ label: 'Reason', value: source.note || 'Not available' }]
  return [
    ...(source.cooldown_until ? [{ label: 'Paused until', value: <Time value={source.cooldown_until} /> }] : []),
    { label: 'Provides', value: source.capabilities.map((name) => CAPABILITY_LABEL[name] ?? label(name)).join(', ') },
    { label: 'Successful requests', value: formatNumber(source.ok_count, { decimals: 0 }) },
    { label: 'Failed requests', value: formatNumber(source.error_count, { decimals: 0 }) },
    { label: 'Last success', value: when(source.last_ok_at) },
    { label: 'Last failure', value: when(source.last_error_at) },
    ...(source.last_error ? [{ label: 'Last error', value: <span className="break-words">{source.last_error}</span> }] : []),
    ...(source.requires_key ? [{ label: 'Access', value: 'Needs an API key' }] : []),
    ...(source.note ? [{ label: 'Notes', value: label(source.note) }] : []),
  ]
}

function SourceCard({ source }: { source: MarketSource }) {
  const toast = useToast()
  const reset = useResetMarketSource()
  const health = sourceHealth(source)
  const titleId = `market-source-${source.name}`
  return (
    <section aria-labelledby={titleId}>
      <Card
        className="h-full"
        title={
          <span className="flex flex-wrap items-center gap-2">
            <span id={titleId}>{source.name}</span>
            <Badge tone={health.tone} icon={health.tone !== 'neutral'}>
              {health.text}
            </Badge>
          </span>
        }
        actions={
          source.enabled ? (
            <Button
              size="sm"
              aria-label={`Reset ${source.name}`}
              leftIcon={<RefreshIcon size={14} />}
              loading={reset.isPending}
              onClick={() => announce(reset.mutateAsync(source.name), { onSuccess: () => toast.success(`${source.name} is asked again at once`), onError: (error) => toast.error(`Could not reset ${source.name}`, error) })}
            >
              Reset
            </Button>
          ) : undefined
        }
      >
        <KeyValueList items={sourceDetails(source)} />
      </Card>
    </section>
  )
}

const accountCount = (count: number) => `${formatNumber(count, { decimals: 0 })} ${count === 1 ? 'account' : 'accounts'}`

/** Which prices accounts trade at, and the change to real prices when they can be had. */
function PricesCard() {
  const prices = useMarketPrices()
  const change = useRealPrices()
  const confirm = useConfirm()
  const toast = useToast()
  const data = prices.data
  const onChange = async () => {
    const ok = await confirm({
      title: 'Change to real prices?',
      description: `${accountCount(data?.accounts_generated ?? 0)} opened on generated prices of real symbols will stand still: no orders, fills or valuations until the owner closes or resets the account. Accounts that hold generated instruments (SYN-…) only go on as before. The server stays on real prices after a restart, too.`,
      confirmLabel: 'Change to real prices',
      tone: 'danger',
    })
    if (ok) announce(change.mutateAsync(), { onSuccess: () => toast.success('The server runs on real prices'), onError: (error) => toast.error('Could not change to real prices', error) })
  }
  if (prices.error && !data) return <ErrorState error={prices.error} title="Could not load the kinds of prices" onRetry={() => void prices.refetch()} />
  return (
    <Card title="Prices of accounts" description="An account is only valued and traded at the kind of prices it was opened with.">
      {data ? (
        <div className="flex flex-col gap-3">
          {data.real_prices_available ? (
            <Callout tone="info" title="Real prices are available">
              <p>The server started while no source answered and runs on generated prices. The sources answer now, but {accountCount(data.accounts_generated)} in use would stand still after a change.</p>
              <Button variant="primary" size="sm" className="mt-2" loading={change.isPending} onClick={() => void onChange()}>
                Change to real prices
              </Button>
            </Callout>
          ) : null}
          {data.accounts_standing_still > 0 ? (
            <Callout tone="warning">
              {accountCount(data.accounts_standing_still)} {data.accounts_standing_still === 1 ? 'stands' : 'stand'} still, because the prices are of another kind than when {data.accounts_standing_still === 1 ? 'it was' : 'they were'} opened. An account goes on when its owner resets it, or when SQ_MARKET_DATA_MODE is set to that kind again.
            </Callout>
          ) : null}
          <KeyValueList
            items={[
              { label: 'Setting', value: data.configured_mode },
              { label: 'Decided by', value: label(data.reason) },
              { label: 'Sources', value: data.sources_answering ? 'Answering' : 'Not answering' },
              { label: 'Accounts on real prices', value: formatNumber(data.accounts_real, { decimals: 0 }) },
              { label: 'Accounts on generated prices of real symbols', value: formatNumber(data.accounts_generated, { decimals: 0 }) },
            ]}
          />
        </div>
      ) : (
        <SkeletonText lines={3} />
      )}
    </Card>
  )
}

export function MarketDataPanel() {
  const meta = useMeta()
  const sources = useMarketSources()
  const mode = meta.data?.data_mode
  const text = mode ? (MODE_TEXT[mode] ?? { label: label(mode), description: 'The data mode is set in the server configuration (SQ_MARKET_DATA_MODE).' }) : null
  return (
    <div className="flex flex-col gap-4">
      <Card title="Data mode" description="Set in the server configuration (SQ_MARKET_DATA_MODE); changing the setting needs a restart.">
        {meta.error && !meta.data ? <ErrorState compact error={meta.error} onRetry={() => void meta.refetch()} /> : text ? (
          <div className="flex flex-col gap-2">
            <p>
              <Badge tone={mode === 'synthetic' ? 'warning' : 'info'} icon={false}>
                {text.label}
              </Badge>
            </p>
            <p className="text-sm text-muted">{text.description}</p>
          </div>
        ) : (
          <SkeletonText lines={2} />
        )}
      </Card>
      <PricesCard />
      {sources.isPending ? (
        <Card title="Sources">
          <SkeletonText lines={4} />
        </Card>
      ) : sources.error ? (
        <ErrorState error={sources.error} title="Could not load the source status" onRetry={() => void sources.refetch()} />
      ) : sources.data.length === 0 ? (
        <Card title="Sources">
          <EmptyState compact title="No source is configured" description="Check SQ_MARKET_PROVIDERS_DISABLED in the server configuration." />
        </Card>
      ) : (
        <>
          <p className="text-sm text-muted">Sources are asked in this order. After repeated failures, a rate limit or a block a source is paused for a while; resetting it ends the pause.</p>
          <div className="grid gap-4 page-lg:grid-cols-2">
            {sources.data.map((source) => (
              <SourceCard key={source.name} source={source} />
            ))}
          </div>
        </>
      )}
    </div>
  )
}
