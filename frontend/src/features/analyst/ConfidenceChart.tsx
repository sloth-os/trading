/**
 * Stated against actual: for each band of confidence a bar for the share that was right and a tick for the mean
 * confidence stated. Both are shares, so they stand on one axis from 0 to 100 %.
 */
import { ChartFrame, useChartTheme } from '@/charts'
import { EmptyState } from '@/ui'

import type { Scorecard } from './api'
import { bandLabel, share, tooFew } from './scorecard'

type Band = Scorecard['summary']['confidence'][number]

const TICKS = [0, 0.25, 0.5, 0.75, 1]

function Row({ band, minimum }: { band: Band; minimum: number }) {
  const theme = useChartTheme()
  const label = bandLabel(band)
  const known = band.actual !== null && band.stated !== null
  const parts = known ? [`${share(band.actual as number)} right, `, `${share(band.stated as number)} stated`] : [`${band.right} of ${band.count} right`]
  return (
    <div className="group contents" data-testid="confidence-band">
      <div className="py-1.5 pr-3 text-xs">
        <div className="whitespace-nowrap text-fg">{label}</div>
        <div className="whitespace-nowrap text-muted">{band.count === 1 ? '1 case' : `${band.count} cases`}</div>
      </div>
      <div className="relative self-stretch" title={`Confidence ${label}: ${parts.join('')}${known ? '' : `. ${tooFew(band.count, minimum)}`}`}>
        {TICKS.map((tick) => (
          <div key={tick} className="absolute inset-y-0 w-px" style={{ left: `${tick * 100}%`, background: tick === 0 || tick === 0.5 ? theme.axis : theme.grid }} />
        ))}
        {known ? (
          <>
            <div className="absolute top-1/2 left-0 h-3 -translate-y-1/2 rounded-r-[4px] group-hover:brightness-110" style={{ width: `${(band.actual as number) * 100}%`, background: theme.categorical[0] }} />
            <div className="absolute top-1/2 h-6 w-[3px] -translate-x-1/2 -translate-y-1/2 rounded-full" style={{ left: `${(band.stated as number) * 100}%`, background: theme.text, boxShadow: `0 0 0 2px ${theme.surface}` }} />
          </>
        ) : null}
      </div>
      <div className="tnum py-1.5 pl-3 text-xs whitespace-nowrap text-fg">
        {parts.map((part) => (
          <span key={part} className="block sm:inline">
            {part}
          </span>
        ))}
      </div>
    </div>
  )
}

export function ConfidenceChart({ card, refreshing }: { card: Scorecard; refreshing?: boolean }) {
  const theme = useChartTheme()
  const bands = card.summary.confidence.filter((band) => band.count > 0)
  return (
    <ChartFrame
      title="Confidence: stated against actual"
      description="An analyst whose confidence can be taken at its word is right in 70% of the cases where it says 70%. A bar that ends before its tick means too much confidence. The line in the middle is a coin toss."
      legend={[
        { id: 'actual', label: 'Direction was right', color: theme.categorical[0] as string, mark: 'rect' },
        { id: 'stated', label: 'Mean confidence stated', color: theme.text, mark: 'line' },
      ]}
      table={{
        caption: 'Confidence stated and share that was right',
        columns: ['Confidence', 'Cases', 'Right', 'Stated, mean', 'Actual share'],
        rows: bands.map((band) => [bandLabel(band), String(band.count), String(band.right), band.stated === null ? '—' : share(band.stated), band.actual === null ? '—' : share(band.actual)]),
      }}
      refreshing={refreshing}
      empty={bands.length === 0}
      emptyState={<EmptyState compact title="No rating with a direction yet" description="“Hold” names no direction, so it cannot be right or wrong." />}
      height={120}
      footer={bands.some((band) => band.actual === null) ? <p className="text-xs text-muted">Bands of fewer than {card.minimum} cases show counts only: a share of so few would be chance.</p> : null}
    >
      <div className="grid grid-cols-[max-content_minmax(4rem,1fr)_max-content] items-center">
        {bands.map((band) => (
          <Row key={band.low} band={band} minimum={card.minimum} />
        ))}
        <div />
        <div className="relative h-5 text-2xs text-muted">
          {[0, 0.5, 1].map((tick) => (
            <span key={tick} className="absolute top-1" style={{ left: `${tick * 100}%`, transform: tick === 0 ? undefined : tick === 1 ? 'translateX(-100%)' : 'translateX(-50%)' }}>
              {share(tick)}
            </span>
          ))}
        </div>
        <div />
      </div>
    </ChartFrame>
  )
}
