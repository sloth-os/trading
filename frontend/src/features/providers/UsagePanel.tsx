/**
 * Model usage: tokens per day (one series, one axis), and the same total broken down by feature and by
 * model as ranked bars. Every chart has its table; the daily allowance on shared providers is a meter.
 */
import { useMemo, useState } from 'react'

import { BarList, TimeSeriesChart } from '@/charts'
import { formatCompact, formatNumber } from '@/lib/format'
import { Card, ErrorState, SegmentedControl, StatTile, Time } from '@/ui'

import { useUsage, type UsageBucket, type UsageRange } from './api'

export const FEATURE_LABELS: Record<string, string> = {
  chat: 'Copilot',
  chat_summary: 'Copilot (summaries)',
  analysis: 'Analyst',
  strategy: 'Strategy builder',
  agent: 'Trading agents',
  explain: 'Explanations',
  test: 'Connection tests',
}

function sumBy(buckets: readonly UsageBucket[], key: (bucket: UsageBucket) => string): { id: string; value: number; requests: number }[] {
  const totals = new Map<string, { value: number; requests: number }>()
  for (const bucket of buckets) {
    const entry = totals.get(key(bucket)) ?? { value: 0, requests: 0 }
    entry.value += bucket.total_tokens
    entry.requests += bucket.requests
    totals.set(key(bucket), entry)
  }
  return [...totals.entries()].map(([id, entry]) => ({ id, ...entry })).sort((a, b) => b.value - a.value)
}

/** One point per calendar day of the range, zero where nothing was used, so gaps read as zero and not as missing. */
export function dailyTokens(buckets: readonly UsageBucket[], start: string, end: string): { time: string; value: number }[] {
  const byDay = new Map<string, number>()
  for (const bucket of buckets) byDay.set(bucket.day.slice(0, 10), (byDay.get(bucket.day.slice(0, 10)) ?? 0) + bucket.total_tokens)
  const points: { time: string; value: number }[] = []
  const last = Date.parse(`${end.slice(0, 10)}T00:00:00Z`)
  for (let day = Date.parse(`${start.slice(0, 10)}T00:00:00Z`); day <= last && points.length < 400; day += 86_400_000) {
    const iso = new Date(day).toISOString().slice(0, 10)
    points.push({ time: iso, value: byDay.get(iso) ?? 0 })
  }
  return points
}

const tokens = (value: number) => `${formatNumber(value, { decimals: 0 })} tokens`

export function UsagePanel() {
  const [range, setRange] = useState<UsageRange>('30d')
  const usage = useUsage(range)
  const data = usage.data
  const totals = (data?.totals ?? {}) as Record<string, number>
  const series = useMemo(() => (data && data.buckets.length > 0 ? dailyTokens(data.buckets, data.start, data.end) : []), [data])
  const byFeature = useMemo(() => sumBy(data?.buckets ?? [], (bucket) => bucket.feature), [data])
  const byModel = useMemo(() => sumBy(data?.buckets ?? [], (bucket) => bucket.model || 'Unknown model'), [data])
  const quota = data?.quota
  const limited = quota !== undefined && quota.limit > 0
  const share = limited ? Math.min(1, quota.used / quota.limit) : 0

  return (
    <Card
      title="Usage"
      description="Every model request is recorded with its token counts. Prompts and answers are never stored in this ledger."
      actions={<SegmentedControl<UsageRange> aria-label="Usage period" size="sm" value={range} onValueChange={setRange} options={[{ value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }, { value: '90d', label: '90 days' }]} />}
    >
      {usage.error ? (
        <ErrorState error={usage.error} onRetry={() => void usage.refetch()} compact />
      ) : (
        <div className="flex flex-col gap-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <StatTile label="Requests" value={formatNumber(totals.requests ?? 0, { decimals: 0 })} hint={`${formatNumber(totals.errors ?? 0, { decimals: 0 })} failed`} loading={usage.isPending} />
            <StatTile label="Input tokens" value={formatCompact(totals.input_tokens ?? 0)} hint={`${formatCompact(totals.cache_read_tokens ?? 0)} read from cache`} loading={usage.isPending} />
            <StatTile label="Output tokens" value={formatCompact(totals.output_tokens ?? 0)} loading={usage.isPending} />
            <StatTile
              label="Shared allowance today"
              value={limited ? `${formatCompact(quota.used)} of ${formatCompact(quota.limit)}` : 'Unlimited'}
              loading={usage.isPending}
              hint={
                limited ? (
                  <span className="flex flex-col gap-1">
                    <span role="meter" aria-label="Share of today’s allowance on shared providers that is used" aria-valuemin={0} aria-valuemax={quota.limit} aria-valuenow={quota.used} className="block h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
                      <span className={share >= 1 ? 'block h-full bg-status-critical' : share >= 0.8 ? 'block h-full bg-status-warning' : 'block h-full bg-accent'} style={{ width: `${Math.round(share * 100)}%` }} />
                    </span>
                    <span>
                      Resets <Time value={quota.resets_at} format="relative" />. Your own providers are not metered.
                    </span>
                  </span>
                ) : (
                  'Your own providers are not metered.'
                )
              }
            />
          </div>
          <TimeSeriesChart
            title="Tokens per day"
            description="Input and output tokens of all features, by calendar day (UTC)."
            series={[{ id: 'tokens', name: 'Tokens', data: series }]}
            formatValue={(value) => formatCompact(value)}
            baseline={0}
            height={200}
            loading={usage.isPending}
            refreshing={usage.isFetching && !usage.isPending}
            emptyState="No model requests in this period."
          />
          <div className="grid gap-4 lg:grid-cols-2">
            <section aria-labelledby="usage-by-feature" className="flex flex-col gap-2">
              <h3 id="usage-by-feature" className="text-sm font-semibold">
                By feature
              </h3>
              <BarList caption="Tokens by feature" labelHeader="Feature" valueHeader="Tokens" loading={usage.isPending} formatValue={tokens} emptyState="Nothing used yet." items={byFeature.map((row) => ({ id: row.id, label: FEATURE_LABELS[row.id] ?? row.id, value: row.value, hint: `${row.requests} requests` }))} />
            </section>
            <section aria-labelledby="usage-by-model" className="flex flex-col gap-2">
              <h3 id="usage-by-model" className="text-sm font-semibold">
                By model
              </h3>
              <BarList caption="Tokens by model" labelHeader="Model" valueHeader="Tokens" loading={usage.isPending} formatValue={tokens} maxItems={8} emptyState="Nothing used yet." items={byModel.map((row) => ({ id: row.id, label: row.id, value: row.value, hint: `${row.requests} requests` }))} />
            </section>
          </div>
        </div>
      )}
    </Card>
  )
}
