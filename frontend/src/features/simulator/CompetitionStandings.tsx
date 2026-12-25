/** The ranking of a competition and the equity lines of its leaders and of the user. */
import { useState } from 'react'

import { TimeSeriesChart, type TimeSeries } from '@/charts'
import { formatMoney } from '@/lib/format'
import { Badge, Callout, Card, Change, DataTable, EmptyState, NotGiven, Time, type Column } from '@/ui'

import type { Competition, CompetitionStanding, CompetitionStandings } from '../trade/types'
import type { useCompetitionStandings } from './competitionApi'
import { sessionDay } from './SessionDate'

/** What each line is recognized by from one answer to the next: the answers carry no identifiers of others. */
function lineKeys(standings: CompetitionStandings | undefined): string[] {
  const seen = new Map<string, number>()
  return (standings?.lines ?? []).map((line) => {
    const entry = standings?.entries[line.entry]
    if (entry?.is_me) return 'me'
    const name = entry?.name ?? ''
    const count = (seen.get(name) ?? 0) + 1
    seen.set(name, count)
    return `member ${name} ${count}` // always with the number: a member may be called "Mia 2" beside two called "Mia"
  })
}

/**
 * The colour of each line belongs to the member, not to the rank: it stays when ranks change, and who is new among the
 * leaders takes a free one. The first ones go to the user and then by name, so that a reload gives the same.
 */
export function assignSlots(before: Readonly<Record<string, number>>, keys: readonly string[]): Readonly<Record<string, number>> {
  if (keys.length === Object.keys(before).length && keys.every((key) => key in before)) return before
  const kept = Object.entries(before).filter(([key]) => keys.includes(key))
  const taken = new Set(kept.map(([, slot]) => slot))
  const slots: Record<string, number> = Object.fromEntries(kept)
  let free = 0
  for (const key of keys.filter((item) => !(item in slots)).toSorted((a, b) => Number(b === 'me') - Number(a === 'me') || a.localeCompare(b))) {
    while (taken.has(free)) free += 1
    slots[key] = free
    taken.add(free)
  }
  return slots
}

function useSlots(keys: readonly string[]): Readonly<Record<string, number>> {
  const [slots, setSlots] = useState<Readonly<Record<string, number>>>({})
  const next = assignSlots(slots, keys)
  if (next !== slots) setSlots(next)
  return next
}

/** Lines are drawn by day; when an account has several points on one day, by time of day. */
export function standingsSeries(standings: CompetitionStandings, slots: Readonly<Record<string, number>> = {}): TimeSeries[] {
  const keys = lineKeys(standings)
  const days = standings.lines.map((line) => line.points.map((point) => sessionDay(point.ts)))
  const daily = days.every((line) => new Set(line).size === line.length)
  return standings.lines.flatMap((line, index) => {
    const key = keys[index] ?? String(index)
    const entry = standings.entries[line.entry]
    if (!entry || line.points.length === 0) return []
    return {
      id: key,
      slot: slots[key],
      name: `${entry.rank === null ? '' : `${entry.rank}. `}${entry.name}${entry.is_me ? ' (you)' : ''}`,
      data: line.points.map((point, at) => ({ time: (daily && days[index]?.[at]) || Math.floor(Date.parse(point.ts) / 1000), value: point.equity })),
    }
  })
}

const missingTrades = (missing: number): string => `${missing} more ${missing === 1 ? 'trade' : 'trades'} needed for a rank`

function describe(standings: CompetitionStandings, competition: Competition): string {
  const by = standings.ranked_by === 'excess_return' ? 'the difference to the benchmark' : 'the return on the starting cash'
  const waiting = competition.rules.rank_by !== standings.ranked_by ? ' until the benchmark has a price for every member' : ''
  return `Ranked by ${by}${waiting}. The benchmark is ${standings.benchmark}, measured from the start or, for those who joined later, from then on. Positions and orders of others are never shown.`
}

export function CompetitionStandingsView({ competition, query }: { competition: Competition; query: ReturnType<typeof useCompetitionStandings> }) {
  const standings = query.data
  const slots = useSlots(lineKeys(standings))
  const replay = competition.market !== 'live'
  const columns: Column<CompetitionStanding>[] = [
    { id: 'rank', header: 'Rank', align: 'right', width: '4rem', cell: (row) => row.rank ?? '—' },
    {
      id: 'name',
      header: 'Member',
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium">{row.name}</span>
          {row.is_me ? <Badge tone="accent">You</Badge> : null}
          {row.withdrawn ? <Badge>Withdrawn</Badge> : null}
          {row.unranked === 'too_few_trades' ? <span className="text-xs text-muted">{missingTrades(row.trades_missing)}</span> : null}
        </span>
      ),
    },
    { id: 'return', header: 'Return', align: 'right', cell: (row) => <Change value={row.return_pct} kind="percent" /> },
    {
      id: 'excess',
      header: 'Vs benchmark',
      align: 'right',
      cell: (row) => (row.excess_return === null ? <NotGiven reason={row.withdrawn ? 'Not given for members who have withdrawn.' : 'The benchmark has no price for this time yet.'} /> : <Change value={row.excess_return} kind="percent" />),
    },
    // On a phone the return says the same: everybody started with the same cash.
    { id: 'equity', header: 'Equity', align: 'right', hideBelow: 'md', cell: (row) => formatMoney(row.equity) },
    { id: 'drawdown', header: 'Maximum drawdown', align: 'right', hideBelow: 'md', cell: (row) => <Change value={row.max_drawdown} kind="percent" /> },
    { id: 'trades', header: 'Trades', align: 'right', hideBelow: 'md', cell: (row) => row.trades },
  ]
  return (
    <>
      {standings?.standstill ? (
        <Callout tone="warning" title="This competition stands still">
          Its accounts trade at {standings.standstill.kind === 'real' ? 'real prices' : 'generated prices'}, but the server has others now. The standings are the last ones at its own prices; it goes on, and is settled, when the prices are of its kind again.
        </Callout>
      ) : null}
      <Card
        flush
        title={standings?.final ? 'Final standings' : 'Standings'}
        description={standings ? describe(standings, competition) : 'Positions and orders of others are never shown.'}
        footer={
          standings ? (
            <span className="text-xs text-muted">
              {standings.final ? 'Final as of ' : 'As of '}
              <Time value={standings.as_of_ts} world={replay} />
              {standings.final ? '. This result does not change any more.' : null}
            </span>
          ) : undefined
        }
      >
        <DataTable
          caption="Standings"
          phoneBelow={42}
          columns={columns}
          rows={standings?.entries}
          rowKey={(_, index) => index}
          loading={query.isPending}
          error={query.error ?? undefined}
          onRetry={() => void query.refetch()}
          empty={<EmptyState title="Nobody takes part yet" description={competition.visibility === 'private' ? 'Give the join code to the people who shall take part.' : 'Every user of this server can join.'} />}
        />
      </Card>
      {standings && standings.entries.length > 0 ? (
        <TimeSeriesChart
          title="Equity"
          description="The leaders and you. All started with the same cash."
          series={standingsSeries(standings, slots)}
          baseline={Number(competition.rules.starting_cash)}
          formatValue={(value) => formatMoney(value)}
          emptyState={<EmptyState compact title="No equity history yet" description="The lines start with the first completed session." />}
        />
      ) : null}
    </>
  )
}
