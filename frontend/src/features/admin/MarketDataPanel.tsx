/** Market-data source status: the data mode of the server and, where the server reports it, each source's health. */
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { useMeta } from '@/app/meta'
import { Badge, Button, Callout, Card, EmptyState, ErrorState, KeyValueList, RefreshIcon, SkeletonText, Time, useToast } from '@/ui'

import { adminKeys, resetMarketSource, useMarketSources, type MarketSource } from './api'

const MODE_TEXT: Record<string, { label: string; description: string }> = {
  synthetic: { label: 'Synthetic', description: 'Prices, bars and news are generated on this server. Nothing is fetched from outside; the numbers are not real market data.' },
  live: { label: 'Live', description: 'Delayed public market data is fetched from the configured sources, with fallbacks when one fails.' },
  hybrid: { label: 'Live with synthetic fallback', description: 'Public sources are tried first; generated data fills in when none answers.' },
}

const HIDDEN = new Set(['name', 'state', 'status', 'healthy', 'ok'])

function label(key: string): string {
  const text = key.replace(/_/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

function display(key: string, value: unknown) {
  if (value === null || value === undefined || value === '') return <span className="text-muted">None</span>
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'string' && /(_at|_until|_ts)$/.test(key) && !Number.isNaN(Date.parse(value))) return <Time value={value} format="relative" />
  if (typeof value === 'object') return <span className="font-mono text-xs break-all">{JSON.stringify(value)}</span>
  return String(value)
}

/** One word for the health of a source, from whichever field the server reports. */
export function sourceHealth(fields: Record<string, unknown>): { tone: 'success' | 'warning' | 'danger' | 'neutral'; text: string } {
  const state = typeof fields.state === 'string' ? fields.state : typeof fields.status === 'string' ? fields.status : null
  if (state) {
    const lower = state.toLowerCase()
    if (['ok', 'healthy', 'closed', 'up'].includes(lower)) return { tone: 'success', text: 'Healthy' }
    if (['open', 'down', 'failed', 'error'].includes(lower)) return { tone: 'danger', text: lower === 'open' ? 'Paused after failures' : 'Failing' }
    if (['half_open', 'half-open', 'degraded', 'cooldown'].includes(lower)) return { tone: 'warning', text: 'Recovering' }
    if (lower === 'disabled') return { tone: 'neutral', text: 'Disabled' }
    return { tone: 'neutral', text: label(state) }
  }
  const flag = typeof fields.healthy === 'boolean' ? fields.healthy : typeof fields.ok === 'boolean' ? fields.ok : null
  if (flag === null) return { tone: 'neutral', text: 'Unknown' }
  return flag ? { tone: 'success', text: 'Healthy' } : { tone: 'danger', text: 'Failing' }
}

function SourceCard({ source }: { source: MarketSource }) {
  const toast = useToast()
  const queryClient = useQueryClient()
  const reset = useMutation({
    mutationFn: () => resetMarketSource(source.name),
    onSuccess: () => {
      toast.success(`${source.name} will be tried again`)
      void queryClient.invalidateQueries({ queryKey: adminKeys.scope('market-sources') })
    },
    onError: (error) => toast.error(`Could not reset ${source.name}`, error),
  })
  const health = sourceHealth(source.fields)
  const items = Object.entries(source.fields)
    .filter(([key]) => !HIDDEN.has(key))
    .map(([key, value]) => ({ label: label(key), value: display(key, value) }))
  return (
    <Card
      title={
        <span className="flex flex-wrap items-center gap-2">
          {source.name}
          <Badge tone={health.tone} icon={health.tone !== 'neutral'}>
            {health.text}
          </Badge>
        </span>
      }
      actions={
        health.tone === 'danger' || health.tone === 'warning' ? (
          <Button size="sm" leftIcon={<RefreshIcon size={14} />} loading={reset.isPending} onClick={() => reset.mutate()}>
            Try again now
          </Button>
        ) : undefined
      }
    >
      {items.length > 0 ? <KeyValueList items={items} /> : <p className="text-sm text-muted">The server reports no further detail for this source.</p>}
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
      <Card title="Data mode" description="Set in the server configuration (SQ_MARKET_DATA_MODE); changing it needs a restart.">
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
      {sources.isPending ? (
        <Card title="Sources">
          <SkeletonText lines={4} />
        </Card>
      ) : sources.error ? (
        <ErrorState error={sources.error} title="Could not load the source status" onRetry={() => void sources.refetch()} />
      ) : sources.data === null ? (
        <Callout tone="info" title="Per-source health is not reported by this server">
          This version of the server does not expose the status of the individual sources. Failures of a source appear in the server log; the pages fall back to the next source on their own.
        </Callout>
      ) : sources.data.length === 0 ? (
        <Card title="Sources">
          <EmptyState compact title="No external source is configured" description={mode === 'synthetic' ? 'Synthetic mode does not use any.' : undefined} />
        </Card>
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          {sources.data.map((source) => (
            <SourceCard key={source.name} source={source} />
          ))}
        </div>
      )}
    </div>
  )
}
