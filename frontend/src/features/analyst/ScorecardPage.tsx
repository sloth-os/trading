/** How the analyst's ratings turned out: per rating, per band of confidence, and against the simplest forecast. */
import { Link, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { formatNumber } from '@/lib/format'
import { Button, Callout, Card, Change, DataTable, EmptyState, ErrorState, Field, NotGiven, PageHeader, RefreshFailed, SegmentedControl, Select, SkeletonText, StatTile, type Column } from '@/ui'

import { AiPage } from '../copilot/AiNav'
import { useScorecard, type FollowedSessions, type Scorecard } from './api'
import { ConfidenceChart } from './ConfidenceChart'
import { FOLLOWED, readFilter, SESSION_MEANING, share, tooFew, verdict, worldChoices } from './scorecard'
import { RatingBadge } from './SignalCard'

type RatingRow = Scorecard['summary']['ratings'][number]

const count = (value: number) => formatNumber(value, { decimals: 0 })
/** A header that takes two lines where the table would be wider than a phone otherwise. */
const inTwoLines = (header: string) => <span className="whitespace-normal">{header}</span>

function Tiles({ card }: { card: Scorecard }) {
  const { measured, symbols, direction } = card.summary
  const reason = tooFew(direction.count, card.minimum)
  return (
    <section aria-label="Key figures" className="grid grid-cols-2 gap-3 page-md:grid-cols-4">
      <StatTile label="Analyses measured" value={count(measured)} hint={`of ${count(card.analyses)} finished`} />
      <StatTile label="Distinct symbols" value={count(symbols)} hint="among those measured" />
      <StatTile label="Direction was right" value={direction.right_share === null ? <NotGiven reason={reason} /> : share(direction.right_share)} hint={direction.right_share === null ? `${count(direction.right)} of ${count(direction.count)}. ${reason}` : `${count(direction.right)} of ${count(direction.count)}; “hold” names no direction`} />
      <StatTile
        label={direction.frequent ? `Always saying “${direction.frequent}”` : 'Always saying the same'}
        value={direction.frequent_share === null ? <NotGiven reason={reason} /> : share(direction.frequent_share)}
        hint={`${count(direction.rises)} rose and ${count(direction.falls)} fell`}
      />
    </section>
  )
}

function RatingsTable({ card }: { card: Scorecard }) {
  const columns: Column<RatingRow>[] = [
    { id: 'rating', header: 'Rating', cell: (row) => <RatingBadge rating={row.rating} /> },
    { id: 'count', header: 'Number', align: 'right', cell: (row) => count(row.count) },
    { id: 'median', header: inTwoLines('Median return'), align: 'right', cell: (row) => (row.median_return === null ? <NotGiven reason={tooFew(row.count, card.minimum)} /> : <Change value={row.median_return} kind="percent" />) },
    {
      id: 'beat',
      header: inTwoLines('Beat the benchmark'),
      align: 'right',
      cell: (row) => (
        <>
          {row.beat_share === null ? <NotGiven reason={tooFew(row.compared, card.minimum)} /> : share(row.beat_share)}
          <span className="block text-xs text-muted">
            {count(row.beat)} of {count(row.compared)}
          </span>
        </>
      ),
    },
  ]
  return (
    <Card title="By rating" description={`Median return and the share that did better than the benchmark are given from ${card.minimum} cases on. After “sell” a low return and a low share are the good result.`} flush>
      <DataTable caption="Returns by rating" columns={columns} rows={card.summary.ratings} rowKey={(row) => row.rating} dense />
    </Card>
  )
}

/** The finished analyses that have no measurement, by reason; nothing is left out without being named. */
function NotMeasured({ card }: { card: Scorecard }) {
  const reasons = [
    { count: card.open, text: 'not due yet, or the price is still awaited' },
    { count: card.no_price, text: 'without a price: the symbol was no longer traded, or the source has nothing on it' },
    { count: card.other_prices, text: 'from before this installation changed between real and generated prices' },
    { count: card.world_gone, text: 'in a replay that ended or was deleted before the day came' },
  ].filter((reason) => reason.count > 0)
  if (reasons.length === 0) return null
  return (
    <Card title="Not measured">
      <ul className="list-disc space-y-1 pl-5 text-sm" aria-label="Analyses that are not measured">
        {reasons.map((reason) => (
          <li key={reason.text}>
            <span className="tnum font-medium">{count(reason.count)}</span> {reason.text}
          </li>
        ))}
      </ul>
    </Card>
  )
}

function Reading({ sessions }: { sessions: number }) {
  return (
    <Card title="How to read this">
      <ul className="list-disc space-y-1 pl-5 text-sm text-fg">
        <li>Each analysis is followed from the open of the next session, the first price one could have acted on, to the close of the last of {sessions} sessions. Dividends are included; costs of trading are not.</li>
        <li>Analyses of the same symbol within {sessions} sessions look at the same price movement. They are not independent, so the number of symbols says more about the evidence than the number of analyses.</li>
        <li>In a replay of real history the model may know from its training what happened next. The live market is the true test.</li>
        <li>Deleted analyses are gone from this page too.</li>
      </ul>
    </Card>
  )
}

function Result({ card, refreshing }: { card: Scorecard; refreshing: boolean }) {
  const sentence = verdict(card)
  return (
    <>
      <Tiles card={card} />
      {card.summary.measured > 0 ? (
        <>
          <Callout tone="info" title={sentence ? 'Better than the simplest forecast?' : 'Too few cases for a verdict'}>
            {sentence ?? `Shares and medians are given from ${card.minimum} cases on. Until then the page shows counts: with so few, a good or a bad figure would be chance.`}
          </Callout>
          <RatingsTable card={card} />
          <Card>
            <ConfidenceChart card={card} refreshing={refreshing} />
          </Card>
        </>
      ) : (
        <Card>
          <EmptyState compact title="Nothing measured yet" description={`An analysis counts here once ${card.sessions} sessions have passed after it: in the live market with the calendar, in a replay as its clock moves.`} />
        </Card>
      )}
      <NotMeasured card={card} />
      <Reading sessions={card.sessions} />
    </>
  )
}

export function ScorecardPage() {
  const [params, setParams] = useSearchParams()
  const filter = readFilter(params)
  const scorecard = useScorecard(filter)
  const card = scorecard.data
  useProvidePageContext({ page: 'Scorecard of the analyst' })
  const change = (name: string, value: string) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        if (value === '' || value === 'all') next.delete(name)
        else next.set(name, value)
        return next
      },
      { replace: true },
    )
  const models = [...new Set([...(card?.models ?? []).map((item) => item.model), ...(filter.model ? [filter.model] : [])])].filter((model) => model !== '')
  const unfiltered = filter.model === '' && filter.world === 'all'

  return (
    <AiPage>
      <PageHeader
        eyebrow={
          <Link to="/ai/analyst" className="text-accent-text hover:underline">
            Analyst
          </Link>
        }
        title="Scorecard"
        description="What prices did after your analyses, and whether the ratings were worth following."
      />
      <div className="flex flex-wrap items-end gap-4" role="group" aria-label="Filters">
        <Field label="Measured after">
          <SegmentedControl<`${FollowedSessions}`>
            aria-label="Measured after"
            value={`${filter.sessions}`}
            onValueChange={(value) => change('sessions', value)}
            options={FOLLOWED.map((sessions) => ({ value: `${sessions}` as const, label: `${sessions} sessions`, title: `About ${SESSION_MEANING[sessions]}` }))}
          />
        </Field>
        <Field label="Model" className="w-52">
          <Select value={filter.model} onValueChange={(value) => change('model', value)} options={[{ value: '', label: 'All models' }, ...models.map((model) => ({ value: model, label: model }))]} />
        </Field>
        <Field label="World" className="w-52">
          <Select value={String(filter.world)} onValueChange={(value) => change('world', value)} options={worldChoices(card, filter.world)} />
        </Field>
      </div>
      <RefreshFailed queries={[scorecard]} />
      {/* The figures of another choice never stand under the name of this one, not even while it loads. */}
      {scorecard.isPending || scorecard.isPlaceholderData ? (
        <Card>
          <SkeletonText lines={6} />
        </Card>
      ) : !card ? (
        <ErrorState error={scorecard.error} title="Could not load the scorecard" onRetry={() => void scorecard.refetch()} />
      ) : card.analyses === 0 ? (
        <Card>
          {unfiltered ? (
            <EmptyState
              title="No finished analyses yet"
              description="Every analysis you request is followed from here on: the page shows how the price moved afterwards."
              action={
                <Button asChild>
                  <Link to="/ai/analyst">Request a report</Link>
                </Button>
              }
            />
          ) : (
            <EmptyState title="No analyses for this choice" description="Choose another model or world." />
          )}
        </Card>
      ) : (
        <Result card={card} refreshing={scorecard.isFetching} />
      )}
    </AiPage>
  )
}
