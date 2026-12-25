/**
 * The analyst's signal: rating (word and arrow, never colour alone), confidence as a meter, horizon,
 * thesis, the evidence for and against, levels, catalysts, risks, the plan and what the data lacked.
 */
import { Link } from 'react-router'

import { cn } from '@/lib/cn'
import { formatNumber, formatPercent } from '@/lib/format'
import { ArrowDownIcon, ArrowUpIcon, Badge, Button, Card, KeyValueList, MinusIcon } from '@/ui'

import { horizonLabel } from './api'
import { confidenceLabel, ratingOf, type Signal } from './signal'

const price = (value: number | null) => (value === null ? 'Not given' : formatNumber(value, { decimals: 2 }))

function Points({ title, items, empty }: { title: string; items: readonly string[]; empty: string }) {
  return (
    <section className="flex min-w-0 flex-col gap-1.5">
      <h4 className="text-sm font-semibold">{title}</h4>
      {items.length > 0 ? (
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {items.map((item) => (
            <li key={item} className="break-words">
              {item}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted">{empty}</p>
      )}
    </section>
  )
}

export function RatingBadge({ rating, className }: { rating: string; className?: string }) {
  const info = ratingOf(rating)
  const Icon = info.direction === 'up' ? ArrowUpIcon : info.direction === 'down' ? ArrowDownIcon : MinusIcon
  return (
    <span className={cn('inline-flex items-center gap-1 font-semibold whitespace-nowrap', info.direction === 'up' ? 'text-up' : info.direction === 'down' ? 'text-down' : 'text-fg', className)}>
      <Icon size={14} aria-hidden="true" />
      {info.label}
    </span>
  )
}

export function ConfidenceMeter({ confidence }: { confidence: number | null }) {
  if (confidence === null) return <span className="text-sm text-muted">Not stated</span>
  const percent = Math.round(confidence * 100)
  return (
    <div className="flex flex-col gap-1">
      <p className="text-sm">
        <span className="font-semibold tabular-nums">{percent}%</span> <span className="text-muted">({confidenceLabel(confidence)})</span>
      </p>
      <div role="meter" aria-label="Model’s stated confidence" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} aria-valuetext={`${percent}%, ${confidenceLabel(confidence)}`} className="h-1.5 w-40 max-w-full overflow-hidden rounded-full bg-surface-3">
        <div className="h-full rounded-full bg-accent" style={{ width: `${percent}%` }} />
      </div>
    </div>
  )
}

/** `onTrade` runs before the link to the order ticket is followed. */
export function SignalCard({ signal, symbol, demo, onTrade }: { signal: Signal; symbol: string; demo: boolean; onTrade: () => void }) {
  const plan = signal.plan
  return (
    <Card
      title={
        <span className="flex flex-wrap items-center gap-2">
          Signal for {symbol}
          <Badge tone="info">AI-generated</Badge>
          {demo ? <Badge tone="warning">Demo output</Badge> : null}
        </span>
      }
      description="A model’s reading of the data pack below. The confidence is the model’s own statement, not a measured probability; the scorecard compares it with what happened."
    >
      <div className="flex flex-col gap-5">
        <dl className="grid gap-4 sm:grid-cols-3">
          <div className="flex flex-col gap-1">
            <dt className="text-xs text-muted">Rating</dt>
            <dd>
              <RatingBadge rating={signal.rating} className="text-lg" />
            </dd>
          </div>
          <div className="flex flex-col gap-1">
            <dt className="text-xs text-muted">Confidence</dt>
            <dd>
              <ConfidenceMeter confidence={signal.confidence} />
            </dd>
          </div>
          <div className="flex flex-col gap-1">
            <dt className="text-xs text-muted">Horizon</dt>
            <dd className="text-sm font-semibold">{horizonLabel(signal.horizon)}</dd>
          </div>
        </dl>
        {signal.thesis ? <p className="text-sm leading-6 break-words">{signal.thesis}</p> : null}
        <div className="grid gap-5 md:grid-cols-2">
          <Points title="Bullish evidence" items={signal.bullPoints} empty="The model found nothing that speaks for a higher price." />
          <Points title="Bearish evidence" items={signal.bearPoints} empty="The model found nothing that speaks for a lower price." />
          <Points title="Risks" items={signal.risks} empty="No risks were named." />
          <Points title="Catalysts" items={signal.catalysts} empty="No catalysts were named." />
        </div>
        <div className="grid gap-5 md:grid-cols-2">
          <section className="flex flex-col gap-1.5">
            <h4 className="text-sm font-semibold">Key levels</h4>
            <KeyValueList
              items={[
                { label: 'Support', value: signal.support.length > 0 ? signal.support.map((level) => formatNumber(level, { decimals: 2 })).join(', ') : 'None given' },
                { label: 'Resistance', value: signal.resistance.length > 0 ? signal.resistance.map((level) => formatNumber(level, { decimals: 2 })).join(', ') : 'None given' },
              ]}
            />
          </section>
          <section className="flex flex-col gap-1.5">
            <h4 className="text-sm font-semibold">Plan</h4>
            {plan ? (
              <>
                <KeyValueList
                  items={[
                    { label: 'Action', value: plan.action.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()) },
                    { label: 'Entry', value: price(plan.entry) },
                    { label: 'Stop', value: price(plan.stop) },
                    { label: 'Target', value: price(plan.target) },
                    { label: 'Position size', value: plan.positionSizePct === null ? 'Not given' : `${formatPercent(plan.positionSizePct / 100, { decimals: 1 })} of equity` },
                  ]}
                />
                <div>
                  <Button size="sm" asChild>
                    <Link to={`/trade?symbol=${encodeURIComponent(symbol)}`} onClick={onTrade}>
                      Open the order ticket for {symbol}
                    </Link>
                  </Button>
                  <p className="mt-1 text-xs text-muted">The ticket opens for you to fill in and preview. An analysis never places an order.</p>
                </div>
              </>
            ) : (
              <p className="text-sm text-muted">No plan: the model gave none, or its levels failed the platform’s plausibility checks and the plan was dropped.</p>
            )}
          </section>
        </div>
        {signal.dataGaps.length > 0 ? <Points title="What the data did not cover" items={signal.dataGaps} empty="" /> : null}
      </div>
    </Card>
  )
}
