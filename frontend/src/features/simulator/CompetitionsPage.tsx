/** Competitions: the public ones, the user's own, joining with a code and creating a new one. */
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useKept } from '@/lib/kept'
import { Badge, Button, Card, DataTable, EmptyState, PlusIcon, SegmentedControl, useCursorPagination, type Column } from '@/ui'

import type { Competition } from '../trade/types'
import { useCompetitions } from './competitionApi'
import { CreateCompetitionDialog } from './CompetitionForms'
import { CompetitionState, CompetitionWindow, MARKET_LABEL } from './competitionText'
import { JoinCodeDialog, JoinWithCodeDialog } from './JoinCode'

type DialogState = { kind: 'create' } | { kind: 'join' } | { kind: 'code'; code: string; competitionId: number } | null

export function CompetitionsPage() {
  const [filter, setFilter] = useKept<'all' | 'mine'>('competitions: filter', 'all')
  const [dialog, setDialog] = useState<DialogState>(null)
  const pager = useCursorPagination('competitions', 50)
  const competitions = useCompetitions({ mine: filter === 'mine', cursor: pager.cursor, limit: pager.limit })
  const navigate = useNavigate()
  const open = (competitionId: number) => void navigate(`/simulator/competitions/${competitionId}`)

  const columns: Column<Competition>[] = [
    {
      id: 'name',
      header: 'Competition',
      cell: (row) => (
        <span className="flex flex-wrap items-center gap-1.5">
          <Link to={`/simulator/competitions/${row.id}`} className="rounded-sm font-medium text-accent-text hover:underline">
            {row.name}
          </Link>
          {row.is_member ? <Badge tone="accent">{row.withdrawn ? 'Withdrawn' : 'Taking part'}</Badge> : null}
          {row.is_organizer ? <Badge>Organizer</Badge> : null}
          {row.visibility === 'private' ? <Badge>Private</Badge> : null}
        </span>
      ),
    },
    { id: 'state', header: 'Status', cell: (row) => <CompetitionState state={row.state} /> },
    { id: 'market', header: 'Market', hideBelow: 'md', cell: (row) => MARKET_LABEL[row.market] },
    { id: 'window', header: 'Window', hideBelow: 'lg', times: true, cell: (row) => <CompetitionWindow competition={row} /> },
    { id: 'members', header: 'Members', align: 'right', nowrap: true, cell: (row) => `${row.members} of ${row.max_members}` },
    { id: 'organizer', header: 'Organized by', hideBelow: 'xl', cell: (row) => <span className="text-muted">{row.organizer ?? 'A deleted user'}</span> },
  ]

  return (
    <>
      <Card
        flush
        title="Competitions"
        description="Everybody starts with the same simulated cash in the same market. The rules of each competition say what decides: the return on that cash, or its difference to the benchmark."
        actions={
          <>
            <SegmentedControl
              aria-label="Filter competitions"
              size="sm"
              value={filter}
              onValueChange={(next) => {
                setFilter(next)
                pager.reset()
              }}
              options={[
                { value: 'all', label: 'All' },
                { value: 'mine', label: 'Mine' },
              ]}
            />
            <Button size="sm" onClick={() => setDialog({ kind: 'join' })}>
              Join with a code
            </Button>
            <Button variant="primary" size="sm" leftIcon={<PlusIcon size={14} />} onClick={() => setDialog({ kind: 'create' })}>
              New competition
            </Button>
          </>
        }
      >
        <DataTable
          caption="Competitions"
          columns={columns}
          rows={competitions.data?.items}
          rowKey={(row) => row.id}
          loading={competitions.isPending}
          refreshing={competitions.isFetching && !competitions.isPending}
          error={competitions.error ?? undefined}
          onRetry={() => void competitions.refetch()}
          pagination={pager.bind(competitions.data, competitions.isFetching)}
          empty={
            <EmptyState
              title={filter === 'mine' ? 'You take part in no competition' : 'No competition yet'}
              description="Create one and invite others, or enter the join code you were given."
              action={
                <Button variant="primary" onClick={() => setDialog({ kind: 'create' })}>
                  Create a competition
                </Button>
              }
            />
          }
        />
      </Card>

      {dialog?.kind === 'create' ? (
        <CreateCompetitionDialog onClose={() => setDialog(null)} onCreated={(competition, code) => (code === null ? open(competition.id) : setDialog({ kind: 'code', code, competitionId: competition.id }))} />
      ) : null}
      {dialog?.kind === 'join' ? <JoinWithCodeDialog onClose={() => setDialog(null)} onJoined={(competition) => open(competition.id)} /> : null}
      {dialog?.kind === 'code' ? <JoinCodeDialog code={dialog.code} onClose={() => open(dialog.competitionId)} /> : null}
    </>
  )
}
