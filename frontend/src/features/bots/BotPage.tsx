/** One bot, addressable by URL: status, what the last evaluation found, the run log and the controls. */
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { formatMoney, formatPrice, formatQty } from '@/lib/format'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, DataTable, DropdownMenu, EmptyState, ErrorState, KeyValueList, MoreIcon, PageHeader, PauseIcon, PlayIcon, RefreshFailed, RefreshIcon, Skeleton, Time, useCursorPagination, useToast, type Column, type MenuItem, type Tone } from '@/ui'

import { useAccounts } from '../simulator/api'
import { WorldName } from '../simulator/WorldName'
import { StandstillNotice } from '../trade/StandstillNotice'
import { useDeployment, useDeploymentMutations, useDeploymentRuns } from './api'
import { BarDay, BotStatusBadge, botStatusHint } from './BotStatus'
import { RemoveBotDialog } from './RemoveBotDialog'
import { firedCount, refusalText, ruleLabel, signalsOf, symbolsOf, type Deployment, type DeploymentRun, type RunSignals } from './types'

const RUN_STATUS: Record<DeploymentRun['status'], { label: string; tone: Tone }> = {
  done: { label: 'Done', tone: 'success' },
  failed: { label: 'Failed', tone: 'danger' },
  skipped: { label: 'Skipped', tone: 'neutral' },
}

export function RunStatusLabel({ status }: { status: DeploymentRun['status'] }) {
  const meta = RUN_STATUS[status] ?? RUN_STATUS.skipped
  return (
    <Badge tone={meta.tone} icon>
      {meta.label}
    </Badge>
  )
}

const sideLabel = (side: string | undefined): string => (side ? side.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()) : '—')

function sizeLabel(intent: { qty?: number; notional?: number }): string {
  if (typeof intent.qty === 'number') return `${formatQty(String(intent.qty))} ${intent.qty === 1 ? 'share' : 'shares'}`
  if (typeof intent.notional === 'number') return `${formatMoney(String(intent.notional))} notional`
  return '—'
}

/** What one evaluation found: rules that fired per symbol, the orders it wanted, what was refused. */
export function SignalsView({ signals }: { signals: RunSignals }) {
  const fired = Object.entries(signals.fired ?? {}).filter(([, rules]) => rules.length > 0)
  const intents = signals.intents ?? []
  const rejections = signals.rejections ?? []
  const notes = signals.notes ?? []
  if (fired.length === 0 && intents.length === 0 && rejections.length === 0 && notes.length === 0) {
    return <p className="text-sm text-muted">No rule fired on this bar: the bot left the account as it was.</p>
  }
  return (
    <div className="flex flex-col gap-4">
      {fired.length > 0 ? (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">Rules that fired</h4>
          <ul className="flex flex-col gap-1">
            {fired.map(([symbol, rules]) => (
              <li key={symbol} className="flex flex-wrap items-center gap-2 text-sm">
                <span className="font-mono font-medium">{symbol}</span>
                {rules.map((rule) => (
                  <Badge key={rule} tone="info">
                    {ruleLabel(rule)}
                  </Badge>
                ))}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {intents.length > 0 ? (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">Orders the bot wanted</h4>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <caption className="sr-only">Orders the bot wanted</caption>
              <thead>
                <tr className="text-left text-xs text-muted">
                  <th scope="col" className="py-1 pr-3 font-medium">Symbol</th>
                  <th scope="col" className="py-1 pr-3 font-medium">Side</th>
                  <th scope="col" className="py-1 pr-3 font-medium">Size</th>
                  <th scope="col" className="py-1 pr-3 text-right font-medium">Reference price</th>
                  <th scope="col" className="py-1 font-medium">Rule</th>
                </tr>
              </thead>
              <tbody>
                {intents.map((intent, index) => (
                  <tr key={`${intent.symbol}-${index}`} className="border-t border-line">
                    <td className="py-1 pr-3 font-mono">{intent.symbol}</td>
                    <td className="py-1 pr-3">
                      {sideLabel(intent.side)}
                      {intent.reduce_only ? <span className="text-muted"> (reduce only)</span> : null}
                    </td>
                    <td className="py-1 pr-3 tabular-nums">{sizeLabel(intent)}</td>
                    <td className="py-1 pr-3 text-right tabular-nums">{typeof intent.ref_price === 'number' ? formatPrice(String(intent.ref_price)) : '—'}</td>
                    <td className="py-1">{intent.tag ? ruleLabel(intent.tag) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
      {rejections.length > 0 ? (
        <Callout tone="warning" title={rejections.length === 1 ? 'One order was refused' : `${rejections.length} orders were refused`}>
          <ul className="list-disc pl-4">
            {rejections.map((rejection, index) => (
              <li key={index}>
                <span className="font-mono">{rejection.symbol ?? '—'}</span> {sideLabel(rejection.side).toLowerCase()}: {refusalText(rejection)}
              </li>
            ))}
          </ul>
        </Callout>
      ) : null}
      {notes.length > 0 ? (
        <ul className="list-disc pl-4 text-sm text-muted">
          {notes.map((note, index) => (
            <li key={index}>{note}</li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

function RunDetail({ run, accountId }: { run: DeploymentRun; accountId: number }) {
  return (
    <div className="flex flex-col gap-3">
      <SignalsView signals={signalsOf(run)} />
      {run.order_ids.length > 0 ? (
        <p className="text-sm">
          Orders sent: <span className="font-mono">{run.order_ids.map((id) => `#${id}`).join(', ')}</span>.{' '}
          <Link to={`/simulator/accounts/${accountId}?tab=orders`} className="text-accent-text hover:underline">
            See them in the account’s orders
          </Link>
        </p>
      ) : null}
      {run.log ? (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">Log</h4>
          <pre tabIndex={0} aria-label="Run log" className="max-h-64 overflow-auto rounded-md border border-line bg-inset p-2 font-mono text-xs whitespace-pre-wrap">
            {run.log}
          </pre>
        </div>
      ) : null}
    </div>
  )
}

function summaryOf(run: DeploymentRun): string {
  const signals = signalsOf(run)
  const fired = firedCount(signals)
  const refused = signals.rejections?.length ?? 0
  const parts = [fired === 0 ? 'No rule fired' : `${fired} ${fired === 1 ? 'rule' : 'rules'} fired`]
  if (run.order_ids.length > 0) parts.push(`${run.order_ids.length} ${run.order_ids.length === 1 ? 'order' : 'orders'}`)
  if (refused > 0) parts.push(`${refused} refused`)
  return parts.join(' · ')
}

function ConfigurationCard({ bot, accountName, worldId }: { bot: Deployment; accountName: string; worldId: number | undefined }) {
  const params = Object.entries(bot.params ?? {})
  const symbols = symbolsOf(bot)
  return (
    <Card title="Configuration">
      <KeyValueList
        layout="grid"
        items={[
          {
            label: 'Strategy',
            value:
              bot.strategy_id !== null ? (
                <Link to={`/strategies/${bot.strategy_id}${bot.strategy_version ? `?version=${bot.strategy_version}` : ''}`} className="text-accent-text hover:underline">
                  Open strategy{bot.strategy_version ? ` (version ${bot.strategy_version})` : ''}
                </Link>
              ) : (
                'Deleted; the bot keeps its copy of the rules'
              ),
          },
          { label: 'Account', value: <Link to={`/simulator/accounts/${bot.account_id}`} className="text-accent-text hover:underline">{accountName}</Link> },
          ...(worldId === undefined ? [] : [{ label: 'World', value: <WorldName worldId={worldId} /> }]),
          { label: 'Symbols', value: <span className="font-mono text-xs break-words">{symbols.join(', ') || '—'}</span>, hint: bot.symbols.length === 0 && symbols.length > 0 ? 'The strategy’s universe' : undefined },
          { label: 'Parameter overrides', value: params.length > 0 ? <span className="font-mono text-xs">{params.map(([name, value]) => `${name} = ${String(value)}`).join(', ')}</span> : 'None' },
          { label: 'Last evaluated bar', value: bot.last_run_ts ? <BarDay value={bot.last_run_ts} /> : 'Not yet' },
          { label: 'Deployed', value: <Time value={bot.created_at} /> },
        ]}
      />
    </Card>
  )
}

/** Keyed by bot: the page of the run log, an open run and the dialog belong to one bot. */
export function BotPage() {
  const { botId } = useParams()
  return <BotView key={botId} id={Number(botId)} />
}

function BotView({ id }: { id: number }) {
  const valid = Number.isInteger(id) && id > 0
  const navigate = useNavigate()
  const toast = useToast()
  const pager = useCursorPagination(25)
  const bot = useDeployment(valid ? id : null)
  const runs = useDeploymentRuns(valid ? id : null, { cursor: pager.cursor, limit: pager.limit })
  const accounts = useAccounts(true)
  const { update, runNow } = useDeploymentMutations()
  const [removing, setRemoving] = useState(false)
  const [openRun, setOpenRun] = useState<number | null>(null)
  const data = bot.data
  useProvidePageContext({ page: 'bot', accountId: data?.account_id, strategyId: data?.strategy_id ?? undefined })

  if (!valid) return <ErrorState error={new Error('This address does not name a bot.')} title="Bot not found" />
  if (bot.isPending) {
    return (
      <div role="status" aria-label="Loading bot" className="flex flex-col gap-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    )
  }
  if (isApiError(bot.error) && bot.error.status === 404) {
    return <EmptyState title="This bot does not exist" description="It may have been deleted." action={<Button asChild><Link to="/bots">Back to the bots</Link></Button>} />
  }
  if (!data) return <ErrorState error={bot.error} title="Could not load the bot" onRetry={() => void bot.refetch()} />

  const account = (accounts.data ?? []).find((item) => item.id === data.account_id)
  const accountName = account?.name ?? `Account ${data.account_id}`
  const setStatus = (status: 'active' | 'paused' | 'stopped') =>
    announce(update.mutateAsync({ id: data.id, status }), {
        onSuccess: () => toast.success(status === 'active' ? 'Bot resumed' : status === 'paused' ? 'Bot paused' : 'Bot stopped'),
        onError: (error) => toast.error('Could not change the bot', error),
      })
  const evaluate = () =>
    announce(runNow.mutateAsync(data.id, { onSuccess: (run) => setOpenRun(run.id) }), {
      onSuccess: (run) => toast.success('Bot evaluated', summaryOf(run)),
      onError: (error) => toast.error('The bot could not run', error),
    })
  const latest = !pager.cursor ? runs.data?.items[0] : undefined
  const menu: MenuItem[] = [
    ...(data.status === 'active' || data.status === 'paused' ? ([{ label: 'Stop', onSelect: () => setStatus('stopped') }, { type: 'separator' }] satisfies MenuItem[]) : []),
    { label: 'Delete bot', tone: 'danger', onSelect: () => setRemoving(true) },
  ]

  const columns: Column<DeploymentRun>[] = [
    { id: 'bar', header: 'Bar', nowrap: true, cell: (row) => <BarDay value={row.world_ts} /> },
    { id: 'status', header: 'Status', cell: (row) => <RunStatusLabel status={row.status} /> },
    {
      id: 'summary',
      header: 'Result',
      cell: (row) => (
        <div className="min-w-0">
          <button type="button" aria-expanded={openRun === row.id} className="rounded-sm text-left text-accent-text hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus" onClick={() => setOpenRun(openRun === row.id ? null : row.id)}>
            {summaryOf(row)}
            {signalsOf(row).manual ? ' · manual' : ''}
          </button>
          {openRun === row.id ? (
            <div className="mt-2 mb-1">
              <RunDetail run={row} accountId={data.account_id} />
            </div>
          ) : null}
        </div>
      ),
    },
    { id: 'ran', header: 'Ran', hideBelow: 'md', nowrap: true, times: true, cell: (row) => <Time value={row.started_at} /> },
  ]

  return (
    <>
      <PageHeader
        eyebrow={<Link to="/bots">Bots</Link>}
        title={data.name}
        name={`${data.name} · Bot`}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <BotStatusBadge status={data.status} />
            <span>{botStatusHint(data.status)}</span>
            <span className="min-w-0">{accountName}</span>
          </span>
        }
        actions={
          <>
            {data.status === 'active' ? (
              <Button leftIcon={<PauseIcon size={16} />} loading={update.isPending} onClick={() => setStatus('paused')}>
                Pause
              </Button>
            ) : (
              <Button variant="primary" leftIcon={<PlayIcon size={16} />} loading={update.isPending} onClick={() => setStatus('active')}>
                {data.status === 'paused' ? 'Resume' : 'Start again'}
              </Button>
            )}
            <Button leftIcon={<RefreshIcon size={16} />} loading={runNow.isPending} disabled={data.status !== 'active'} title={data.status !== 'active' ? 'Resume the bot to evaluate it.' : undefined} onClick={evaluate}>
              Run now
            </Button>
            <DropdownMenu
              align="end"
              items={menu}
              trigger={
                <Button aria-label="More actions" leftIcon={<MoreIcon size={16} />}>
                  More
                </Button>
              }
            />
          </>
        }
      />
      <div className="flex flex-col gap-4">
        <RefreshFailed queries={[bot, runs]} />
        <StandstillNotice standstill={account?.standstill} competitionId={account?.competition_id} worldKind={account?.world_kind} />
        {data.error ? (
          <Callout tone={data.status === 'error' ? 'danger' : 'warning'} title={data.status === 'error' ? 'The bot stopped itself' : `Last run failed (${data.consecutive_failures} in a row)`}>
            {data.error}
          </Callout>
        ) : null}
        <Card title="Last signals" description={latest ? <>Bar of <BarDay value={latest.world_ts} /></> : undefined} actions={latest ? <RunStatusLabel status={latest.status} /> : undefined}>
          {runs.isPending ? (
            <Skeleton className="h-16 w-full" />
          ) : runs.error && !runs.data ? (
            <ErrorState compact error={runs.error} title="Could not load the last run" onRetry={() => void runs.refetch()} />
          ) : latest ? (
            <SignalsView signals={signalsOf(latest)} />
          ) : pager.cursor ? (
            <p className="text-sm text-muted">Go back to the first page of the run log to see the latest signals.</p>
          ) : (
            <EmptyState title="Not evaluated yet" description="The bot evaluates when the next bar of its world completes. In a replay world, advance the clock; “Run now” evaluates the current bar at once." />
          )}
        </Card>
        <Card title="Run log" description="One entry per evaluated bar, newest first. Open a result for its signals, orders and log." flush>
          <DataTable
            caption="Run log"
            columns={columns}
            rows={runs.data?.items}
            rowKey={(row) => row.id}
            loading={runs.isPending}
            refreshing={runs.isFetching && !runs.isPending}
            error={runs.error}
            onRetry={() => void runs.refetch()}
            pagination={pager.bind(runs.data, runs.isFetching)}
            empty={<EmptyState title="No runs yet" description="Runs appear here as the bot evaluates completed bars." />}
          />
        </Card>
        <ConfigurationCard bot={data} accountName={accountName} worldId={account?.world_id} />
      </div>
      <RemoveBotDialog
        bot={removing ? data : null}
        onOpenChange={(open) => !open && setRemoving(false)}
        onRemoved={() => {
          setRemoving(false)
          void navigate('/bots')
        }}
      />
    </>
  )
}
