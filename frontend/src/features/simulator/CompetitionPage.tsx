/** One competition: what is played, its clock, the standings, and what a member or the organizer can do. */
import { useEffect, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { useSelection } from '@/app/selection'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, ConfirmDialog, DropdownMenu, ErrorState, KeyValueList, MoreIcon, RefreshFailed, Skeleton, Time, useToast, type MenuItem } from '@/ui'

import type { Competition } from '../trade/types'
import { useWorld } from './api'
import { useCompetition, useCompetitionMutations, useCompetitionStandings } from './competitionApi'
import { EditCompetitionDialog } from './CompetitionForms'
import { CompetitionStandingsView } from './CompetitionStandings'
import { competitionRules, CompetitionState, CompetitionWindow, fairness, MARKET_LABEL } from './competitionText'
import { JoinCodeDialog } from './JoinCode'
import { useSelect } from './useSelect'
import { WorldClockControls } from './WorldClockControls'

function Phase({ competition }: { competition: Competition }) {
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
  if (competition.state === 'settling') return <Callout tone="info" title="The competition is over">Orders are no longer accepted. The final standings are being made.</Callout>
  if (competition.state === 'finished') return <Callout tone="success" title="The competition is over">The standings below are final.</Callout>
  return null
}

/** Whether a user who does not take part could join now. The server decides; this explains the button. */
function joinState(competition: Competition): { offered: boolean; reason: string | null } {
  if (competition.is_member) return { offered: false, reason: null }
  if (competition.state === 'settling' || competition.state === 'finished') return { offered: false, reason: null }
  if (competition.state === 'running' && !competition.rules.late_join) return { offered: false, reason: 'It has started and takes no more members.' }
  if (competition.members >= competition.max_members) return { offered: false, reason: 'It is full.' }
  return { offered: competition.visibility === 'public' || competition.is_organizer, reason: null }
}

/** Selects the competition's account everywhere, then opens the trading page. */
function TradeButton({ worldId, accountId }: { worldId: number; accountId: number }) {
  const selection = useSelection()
  const select = useSelect()
  const navigate = useNavigate()
  const [going, setGoing] = useState(false)
  const ready = selection.worldId === worldId && selection.accountId === accountId
  useEffect(() => {
    if (going && ready) void navigate('/trade')
  }, [going, ready, navigate])
  return (
    <Button
      variant="primary"
      loading={going}
      onClick={() => {
        setGoing(true)
        select(worldId, accountId)
      }}
    >
      Trade
    </Button>
  )
}

type DialogState = { kind: 'edit' | 'leave' | 'delete' | 'renew' } | { kind: 'code'; code: string } | null

function Detail({ competition, refreshFailed }: { competition: Competition; refreshFailed: ReactNode }) {
  const access = competition.is_member || competition.can_manage
  const replay = competition.market !== 'live'
  const world = useWorld(access && replay ? competition.world_id : null)
  const playing = world.data?.status === 'running'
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
            {competition.is_member ? <Badge tone="accent">{competition.withdrawn ? 'You have withdrawn' : 'You take part'}</Badge> : null}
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
                  onError: (error) => toast.error('Could not join', error),
                })
              }
            >
              Join
            </Button>
          ) : null}
          {active && competition.account_id !== null ? <TradeButton worldId={competition.world_id} accountId={competition.account_id} /> : null}
          {menu.length > 0 ? <DropdownMenu trigger={<Button leftIcon={<MoreIcon size={14} />}>Manage</Button>} items={menu} /> : null}
        </div>
      </div>
      {refreshFailed}
      <Phase competition={competition} />
      {competition.withdrawn ? <Callout tone="info" title="You have withdrawn">Your account is closed. You can still follow the competition, but not join it again.</Callout> : null}
      {replay && access ? <WorldClockControls worldId={competition.world_id} /> : null}
      {access ? <CompetitionStandingsView competition={competition} query={standings} /> : <Callout tone="info">The standings are visible to those who take part.</Callout>}
      <div className="grid gap-4 lg:grid-cols-2">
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
              { label: 'Organizer', value: competition.organizer ?? 'A deleted user' },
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
              ? 'Your account in it is removed. You can join again before the start.'
              : 'Working orders are canceled, your account is closed and you are listed as withdrawn. You cannot join again.'
          }
          confirmLabel="Leave"
          tone="danger"
          onConfirm={async () => {
            await leave.mutateAsync(competition.id)
            toast.success('You have left the competition', competition.name)
            setDialog(null)
          }}
        />
      ) : null}
      {dialog?.kind === 'delete' ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setDialog(null)}
          title={`Delete ${competition.name}?`}
          description="The competition, its accounts, their orders and the standings are removed for everybody. This cannot be undone."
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
  if (!query.data) return <ErrorState title="Could not open the competition" error={query.error} onRetry={() => void query.refetch()} />
  return <Detail key={id} competition={query.data} refreshFailed={<RefreshFailed queries={[query]} />} />
}
