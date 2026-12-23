/** The ranking of a competition and the equity lines of its leaders and of the user. */
import { TimeSeriesChart, type TimeSeries } from '@/charts'
import { formatMoney } from '@/lib/format'
import { Badge, Callout, Card, Change, DataTable, EmptyState, NotGiven, Time, type Column } from '@/ui'

import type { Competition, CompetitionStanding, CompetitionStandings } from '../trade/types'
import type { useCompetitionStandings } from './competitionApi'

/** Lines are drawn by day; when an account has several points on one day, by time of day. */
export function standingsSeries(standings: CompetitionStandings): TimeSeries[] {
  const daily = standings.lines.every((line) => new Set(line.points.map((point) => point.ts.slice(0, 10))).size === line.points.length)
  return standings.lines.flatMap((line) => {
    const entry = standings.entries[line.entry]
    if (!entry || line.points.length === 0) return []
    return {
      id: String(line.entry),
      name: `${entry.rank === null ? '' : `${entry.rank}. `}${entry.name}${entry.is_me ? ' (you)' : ''}`,
      data: line.points.map((point) => ({ time: daily ? point.ts.slice(0, 10) : Math.floor(Date.parse(point.ts) / 1000), value: point.equity })),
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
  const replay = competition.market !== 'live'
  const columns: Column<CompetitionStanding>[] = [
    { id: 'rank', header: 'Rank', align: 'right', width: '4rem', cell: (row) => row.rank ?? '—' },
    {
      id: 'name',
      header: 'Member',
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium wrap-anywhere">{row.name}</span>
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
          series={standingsSeries(standings)}
          baseline={Number(competition.rules.starting_cash)}
          formatValue={(value) => formatMoney(value)}
          emptyState={<EmptyState compact title="No equity history yet" description="The lines start with the first completed session." />}
        />
      ) : null}
    </>
  )
}
