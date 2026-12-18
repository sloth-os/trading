/** The user's bots: deployments of a strategy version on a paper account. */
import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useSelection } from '@/app/selection'
import { Button, Card, DataTable, EmptyState, PageHeader, PlusIcon, Time, useToast, type Column } from '@/ui'

import { useAccounts } from '../simulator/api'
import { useDeploymentMutations, useDeployments } from './api'
import { BotStatusBadge } from './BotStatus'
import { DeployDialog } from './DeployDialog'
import { RemoveBotDialog } from './RemoveBotDialog'
import type { Deployment } from './types'

function positiveInt(text: string | null): number | null {
  const value = Number(text)
  return text !== null && Number.isInteger(value) && value > 0 ? value : null
}

export function BotsPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const { accountId } = useSelection()
  const [searchParams, setSearchParams] = useSearchParams()
  const deployStrategy = positiveInt(searchParams.get('deploy'))
  const deployVersion = positiveInt(searchParams.get('version'))
  const [deployOpen, setDeployOpen] = useState(deployStrategy !== null)
  const [removing, setRemoving] = useState<Deployment | null>(null)
  const deployments = useDeployments()
  const accounts = useAccounts(true)
  const { update, runNow } = useDeploymentMutations()
  const accountName = useMemo(() => new Map((accounts.data ?? []).map((account) => [account.id, account.name])), [accounts.data])

  // A link such as /bots?deploy=7 opens the form for that strategy.
  useEffect(() => {
    if (deployStrategy !== null) setDeployOpen(true)
  }, [deployStrategy])
  const closeDeploy = (open: boolean) => {
    setDeployOpen(open)
    if (!open && deployStrategy !== null) setSearchParams({}, { replace: true })
  }

  const setStatus = (row: Deployment, status: 'active' | 'paused') =>
    update.mutate({ id: row.id, status }, { onSuccess: () => toast.success(status === 'active' ? `${row.name} resumed` : `${row.name} paused`), onError: (error) => toast.error(`Could not ${status === 'active' ? 'resume' : 'pause'} the bot`, error) })

  const columns: Column<Deployment>[] = [
    {
      id: 'name',
      header: 'Bot',
      cell: (row) => (
        <div className="min-w-0">
          <Link to={`/bots/${row.id}`} className="font-medium text-accent-text hover:underline">
            {row.name}
          </Link>
          {row.error ? <p className="line-clamp-1 max-w-md text-xs text-danger">{row.error}</p> : null}
        </div>
      ),
    },
    { id: 'status', header: 'Status', cell: (row) => <BotStatusBadge status={row.status} /> },
    { id: 'account', header: 'Account', hideBelow: 'md', cell: (row) => accountName.get(row.account_id) ?? `Account ${row.account_id}` },
    {
      id: 'strategy',
      header: 'Strategy',
      hideBelow: 'md',
      cell: (row) =>
        row.strategy_id !== null ? (
          <Link to={`/strategies/${row.strategy_id}`} className="text-accent-text hover:underline">
            {typeof row.spec.name === 'string' ? row.spec.name : 'Strategy'}
            {row.strategy_version ? ` v${row.strategy_version}` : ''}
          </Link>
        ) : (
          <span className="text-muted">{typeof row.spec.name === 'string' ? row.spec.name : 'Deleted'}</span>
        ),
    },
    { id: 'symbols', header: 'Symbols', align: 'right', hideBelow: 'lg', cell: (row) => <span title={row.symbols.join(', ')}>{row.symbols.length}</span> },
    { id: 'last', header: 'Last evaluated bar', hideBelow: 'lg', nowrap: true, cell: (row) => (row.last_run_ts ? <Time value={row.last_run_ts} format="date" world /> : <span className="text-muted">Never</span>) },
  ]

  return (
    <>
      <PageHeader
        title="Bots"
        description="A bot runs one strategy version on one paper account: after every completed bar it evaluates the rules and submits simulated orders. Every order can be traced to the rule that caused it."
        actions={
          <Button variant="primary" leftIcon={<PlusIcon size={14} />} onClick={() => setDeployOpen(true)}>
            Deploy a bot
          </Button>
        }
      />
      <Card flush>
        <DataTable
          caption="Bots"
          columns={columns}
          rows={deployments.data?.items}
          rowKey={(row) => row.id}
          loading={deployments.isPending}
          refreshing={deployments.isFetching && !deployments.isPending}
          error={deployments.error}
          onRetry={() => void deployments.refetch()}
          empty={
            <EmptyState
              title="No bots yet"
              description="Backtest a strategy first; when the evidence holds up, deploy it on a paper account in a replay world or the live world."
              action={
                <Button variant="primary" onClick={() => setDeployOpen(true)}>
                  Deploy a bot
                </Button>
              }
            />
          }
          rowActions={(row) => [
            { label: 'Open', onSelect: () => void navigate(`/bots/${row.id}`) },
            ...(row.status === 'active'
              ? [
                  { label: 'Pause', onSelect: () => setStatus(row, 'paused') },
                  { label: 'Run now', onSelect: () => runNow.mutate(row.id, { onSuccess: () => toast.success('Bot evaluated', 'The run is in its log.'), onError: (error) => toast.error('The bot could not run', error) }) },
                ]
              : [{ label: 'Resume', onSelect: () => setStatus(row, 'active') }]),
            { label: 'Delete', tone: 'danger' as const, onSelect: () => setRemoving(row) },
          ]}
        />
      </Card>
      <DeployDialog
        open={deployOpen}
        onOpenChange={closeDeploy}
        initial={deployStrategy !== null ? { strategyId: deployStrategy, version: deployVersion } : undefined}
        accountId={accountId}
        onDeployed={(deployment) => {
          toast.success('Bot deployed', deployment.status === 'active' ? 'It evaluates the next completed bar.' : 'It is paused: resume it to start trading.')
          void navigate(`/bots/${deployment.id}`)
        }}
      />
      <RemoveBotDialog bot={removing} onOpenChange={(open) => !open && setRemoving(null)} onRemoved={() => setRemoving(null)} />
    </>
  )
}
