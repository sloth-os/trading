/** One competition: what is played, its clock, the standings, and what a member or the organizer can do. */
import { useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { isApiError } from '@/lib/api'
import { usePageTitle } from '@/lib/hooks'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, ConfirmDialog, DropdownMenu, EmptyState, ErrorState, KeyValueList, MoreIcon, RefreshFailed, Skeleton, Time, useToast, type MenuItem } from '@/ui'

import type { Competition } from '../trade/types'
import { seesStandings, useCompetition, useCompetitionMutations, useCompetitionStandings, useCompetitionWorld } from './competitionApi'
import { EditCompetitionDialog } from './CompetitionForms'
import { CompetitionStandingsView } from './CompetitionStandings'
import { competitionRules, CompetitionState, CompetitionWindow, fairness, joinState, MARKET_LABEL } from './competitionText'
import { noticeFailure } from './forms'
import { JoinCodeDialog } from './JoinCode'
import { TradeButton } from './TradeButton'
import { WorldClockControls } from './WorldClockControls'

/**
 * `standings`: what the reader sees below, nothing while they are still loading. The final ones arrive a moment after the
 * word that the competition is over.
 */
function Phase({ competition, standings }: { competition: Competition; standings: 'none' | 'preliminary' | 'final' }) {
  const live = competition.market === 'live'
  if (competition.state === 'scheduled') {
    return (
      <Callout tone="info" title="The competition has not started">
        {live ? (
          <>
            Orders are accepted from <Time value={competition.start_at} />.
          </>
        ) : competition.can_manage ? (
          'It starts with the first step of the clock. Wait until everybody has joined.'
        ) : (
          'It starts when the organizer moves the clock for the first time. Orders are accepted from then on.'
        )}
      </Callout>
    )
  }
  if (competition.state === 'settling' || (competition.state === 'finished' && standings === 'preliminary')) {
    return (
      <Callout tone="info" title="The competition is over">
        Orders are no longer accepted. The final standings are being made.
        {live && ' After the closing bell this takes about 20 minutes, until the closing prices are settled.'}
        {live && standings === 'preliminary' && ' The standings below are preliminary.'}
      </Callout>
    )
  }
  if (competition.state === 'finished') return <Callout tone="success" title="The competition is over">{standings === 'final' ? 'The standings below are final.' : 'Orders are no longer accepted.'}</Callout>
  return null
}

type DialogState = { kind: 'edit' | 'leave' | 'delete' | 'renew' } | { kind: 'code'; code: string } | null

function Detail({ competition, refreshFailed }: { competition: Competition; refreshFailed: ReactNode }) {
  usePageTitle('detail', competition.name)
  const access = seesStandings(competition)
  const replay = competition.market !== 'live'
  const playing = useCompetitionWorld(competition).data?.status === 'running'
  // The page holds this query; here it is only asked more often while the clock plays.
  useCompetition(competition.id, playing)
  const standings = useCompetitionStandings(competition, playing)
  const { join, leave, remove, renewCode } = useCompetitionMutations()
  const [dialog, setDialog] = useState<DialogState>(null)
  const navigate = useNavigate()
  const toast = useToast()

  const over = competition.state === 'settling' || competition.state === 'finished'
  const joining = joinState(competition)
  const active = competition.is_member && !competition.withdrawn && !over
  /** Whoever leaves before the start is no member any more, and a private competition shows itself to nobody else. */
  const goneAfterLeaving = competition.visibility === 'private' && competition.state === 'scheduled' && !competition.can_manage
  const menu: MenuItem[] = [
    ...(competition.can_manage && !over ? [{ label: 'Edit', onSelect: () => setDialog({ kind: 'edit' }) }] : []),
    ...(competition.can_manage && !over && competition.visibility === 'private' ? [{ label: 'New join code', onSelect: () => setDialog({ kind: 'renew' }) }] : []),
    ...(active ? [{ label: 'Leave the competition', tone: 'danger' as const, onSelect: () => setDialog({ kind: 'leave' }) }] : []),
    ...(competition.can_manage ? [{ label: 'Delete the competition', tone: 'danger' as const, onSelect: () => setDialog({ kind: 'delete' }) }] : []),
  ]

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <Link to="/simulator/competitions" className="rounded-sm text-xs text-muted hover:underline">
            Competitions
          </Link>
          <h2 className="text-lg font-semibold break-words">{competition.name}</h2>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-sm text-muted">
            <CompetitionState state={competition.state} />
            {competition.visibility === 'private' ? <Badge>Private</Badge> : null}
            {competition.is_member ? <Badge tone="accent">{competition.withdrawn ? 'You have withdrawn' : over ? 'You took part' : 'You take part'}</Badge> : null}
            <span>
              {MARKET_LABEL[competition.market]}, <CompetitionWindow competition={competition} />
            </span>
          </div>
          {competition.description ? <p className="mt-2 max-w-prose text-sm break-words whitespace-pre-line">{competition.description}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {joining.reason ? <span className="text-sm text-muted">{joining.reason}</span> : null}
          {joining.offered ? (
            <Button
              variant="primary"
              loading={join.isPending}
              onClick={() =>
                announce(join.mutateAsync(competition.id), {
                  onSuccess: () => toast.success('Joined', `Your account in ${competition.name} is open.`),
                  onError: noticeFailure(toast, 'Could not join', 'You may have joined. This page shows it once the server answers again.'),
                })
              }
            >
              Join
            </Button>
          ) : null}
          {active && competition.account_id !== null ? <TradeButton worldId={competition.world_id} accountId={competition.account_id} /> : null}
          {!active && competition.account_id !== null ? (
            <Button asChild variant="primary">
              <Link to={`/simulator/accounts/${competition.account_id}`}>Your orders and performance</Link>
            </Button>
          ) : null}
          {menu.length > 0 ? <DropdownMenu trigger={<Button leftIcon={<MoreIcon size={14} />}>Manage</Button>} items={menu} /> : null}
        </div>
      </div>
      {refreshFailed}
      <Phase competition={competition} standings={!access || !standings.data ? 'none' : standings.data.final ? 'final' : 'preliminary'} />
      {competition.withdrawn ? <Callout tone="info" title="You have withdrawn">Your account is closed. You can still follow the competition, but not join it again.</Callout> : null}
      {replay && access ? <WorldClockControls worldId={competition.world_id} /> : null}
      {access ? <CompetitionStandingsView competition={competition} query={standings} /> : <Callout tone="info">The standings are visible to those who take part.</Callout>}
      <div className="grid gap-4 page-lg:grid-cols-2">
        <Card title="Rules" description={joining.offered ? 'Read them before you join. They are the same for every account and cannot be changed.' : 'The same for every account. They cannot be changed.'}>
          <KeyValueList items={competitionRules(competition)} />
        </Card>
        <Card title="About">
          <KeyValueList
            items={[
              { label: 'Market', value: MARKET_LABEL[competition.market] },
              { label: 'Window', value: <CompetitionWindow competition={competition} /> },
              { label: 'Clock', value: replay ? 'Moved by the organizer only' : 'The real clock' },
              { label: 'Members', value: `${competition.members} of ${competition.max_members}` },
              { label: 'Organizer', value: <span className="wrap-anywhere">{competition.organizer ?? 'A deleted user'}</span> },
            ]}
          />
          <h3 className="mt-4 text-xs font-medium text-muted">Fairness</h3>
          <p className="mt-1 text-sm">{fairness(competition.market)}</p>
        </Card>
      </div>

      {dialog?.kind === 'edit' ? <EditCompetitionDialog competition={competition} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'code' ? <JoinCodeDialog code={dialog.code} onClose={() => setDialog(null)} /> : null}
      {dialog?.kind === 'renew' ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setDialog((current) => (current?.kind === 'renew' ? null : current))}
          title="Make a new join code?"
          description="The present code stops working at once. Members who have joined stay."
          confirmLabel="Make a new code"
          unsure="A new code may have been made, and then the one before has stopped working. No page shows it: make another one."
          onConfirm={async () => {
            const { join_code } = await renewCode.mutateAsync(competition.id)
            setDialog({ kind: 'code', code: join_code })
          }}
        />
      ) : null}
      {dialog?.kind === 'leave' ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setDialog(null)}
          title={`Leave ${competition.name}?`}
          description={
            competition.state === 'scheduled'
              ? `Your account in it is removed, with its bots and agents. You can join again before the start${goneAfterLeaving ? ', with the join code' : ''}.`
              : 'Working orders are canceled, your account is closed and you are listed as withdrawn. You cannot join again.'
          }
          confirmLabel="Leave"
          tone="danger"
          onConfirm={async () => {
            await leave.mutateAsync(competition.id)
            toast.success('You have left the competition', competition.name)
            if (goneAfterLeaving) void navigate('/simulator/competitions')
            else setDialog(null)
          }}
        />
      ) : null}
      {dialog?.kind === 'delete' ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setDialog(null)}
          title={`Delete ${competition.name}?`}
          description="The competition is removed for everybody, with its accounts, their orders, bots and agents, and the standings. This cannot be undone."
          confirmLabel="Delete competition"
          tone="danger"
          onConfirm={async () => {
            await remove.mutateAsync(competition.id)
            toast.success('Competition deleted', competition.name)
            void navigate('/simulator/competitions')
          }}
        />
      ) : null}
    </div>
  )
}

export function CompetitionPage() {
  const { competitionId } = useParams()
  const id = Number(competitionId)
  const query = useCompetition(id)
  if (query.isPending) return <Skeleton className="h-64 w-full" />
  if (isApiError(query.error) && query.error.status === 404) {
    return <EmptyState title="This competition does not exist" description="It may have been deleted, or it is private and you do not take part." action={<Button asChild><Link to="/simulator/competitions">Back to the competitions</Link></Button>} />
  }
  if (!query.data) return <ErrorState title="Could not open the competition" error={query.error} onRetry={() => void query.refetch()} />
  return <Detail key={id} competition={query.data} refreshFailed={<RefreshFailed queries={[query]} />} />
}
