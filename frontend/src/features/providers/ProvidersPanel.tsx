/**
 * The list of model providers with their actions: test, capability check, make default, edit, delete.
 * Used by Settings > Model providers (scope `user`) and by the administration area (scope `system`).
 */
import { useState } from 'react'

import { errorMessage } from '@/lib/api'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, Card, DataTable, Dialog, EmptyState, ErrorState, PlusIcon, Spinner, Time, useConfirm, useToast, type Column } from '@/ui'

import { usePresets, useProviderMutations, useProviders, type CapabilityReport, type ConnectionResult, type Provider, type ProviderScope } from './api'
import { ConnectionReport } from './ConnectionReport'
import { PROTOCOL_LABELS } from './form'
import { ProviderForm } from './ProviderForm'
import { DEMO_LABEL } from './ProviderPicker'

const CAPABILITY_NAMES: Record<string, string> = {
  stream_usage: 'Token usage in streams',
  tools: 'Tool calling',
  parallel_tools: 'Parallel tool calls',
  json_schema: 'Structured output (JSON schema)',
  json_mode: 'JSON mode',
  strict_tools: 'Strict tool schemas',
}

function capabilityName(name: string): string {
  return CAPABILITY_NAMES[name] ?? name.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

interface Probe {
  name: string
  passed: boolean | null
  detail: string
}

function probesOf(report: CapabilityReport): Probe[] {
  return report.probes.map((probe) => {
    const row = probe as Record<string, unknown>
    return { name: String(row.name ?? ''), passed: typeof row.passed === 'boolean' ? row.passed : null, detail: typeof row.detail === 'string' ? row.detail : '' }
  })
}

function CapabilityDialog({ provider, report, pending, error, onClose }: { provider: Provider; report: CapabilityReport | null; pending: boolean; error: unknown; onClose: () => void }) {
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title={`Capability check: ${provider.name}`}
      description="A handful of small requests show what the endpoint supports. The result is remembered and decides which optional parameters are sent."
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {pending ? (
        <p className="flex items-center gap-2 text-sm text-muted" role="status">
          <Spinner size={16} /> Probing the endpoint…
        </p>
      ) : error ? (
        <ErrorState error={error} compact />
      ) : report ? (
        <div className="flex flex-col gap-3">
          <ul className="flex flex-col divide-y divide-line">
            {probesOf(report).map((probe) => (
              <li key={probe.name} className="flex flex-col gap-1 py-2 sm:flex-row sm:items-start sm:gap-3">
                <span className="w-56 shrink-0 text-sm font-medium">{capabilityName(probe.name)}</span>
                <span className="flex min-w-0 flex-col items-start gap-0.5">
                  <Badge tone={probe.passed === true ? 'success' : probe.passed === false ? 'warning' : 'neutral'} icon={probe.passed !== null}>
                    {probe.passed === true ? 'Supported' : probe.passed === false ? 'Not supported' : 'Not determined'}
                  </Badge>
                  {probe.detail ? <span className="text-xs break-words text-muted">{probe.detail}</span> : null}
                </span>
              </li>
            ))}
          </ul>
          {report.flags.tools === false ? (
            <Callout tone="warning">
              The copilot and the agents need a model that calls tools. They will not work with {provider.default_model}; another model of this provider may do.
            </Callout>
          ) : null}
          <p className="text-xs text-muted">{report.requests} test requests were sent.</p>
        </div>
      ) : null}
    </Dialog>
  )
}

function statusBadge(provider: Provider) {
  if (provider.demo) return <Badge tone="warning">Demo</Badge>
  if (!provider.enabled) return <Badge>Disabled</Badge>
  if (provider.last_test_ok === true) return <Badge tone="success" icon>Connected</Badge>
  if (provider.last_test_ok === false) return <Badge tone="danger" icon>Test failed</Badge>
  return <Badge>Not tested</Badge>
}

export function ProvidersPanel({ scope = 'user' }: { scope?: ProviderScope }) {
  const system = scope === 'system'
  const providers = useProviders(scope)
  const presets = usePresets()
  const { update, remove, test, capabilities } = useProviderMutations(scope)
  const confirm = useConfirm()
  const toast = useToast()
  const [editing, setEditing] = useState<Provider | 'new' | null>(null)
  const [tested, setTested] = useState<{ provider: Provider; result: ConnectionResult } | null>(null)
  const [testingId, setTestingId] = useState<number | null>(null)
  const [checking, setChecking] = useState<Provider | null>(null)

  const runTest = (provider: Provider) => {
    setTestingId(provider.id)
    announce(test.mutateAsync(provider.id, { onSuccess: (result) => setTested({ provider, result }), onSettled: () => setTestingId(null) }), {
      onError: (error) => toast.error(`Could not test ${provider.name}`, error),
    })
  }
  const makeDefault = (provider: Provider, isDefault: boolean) =>
    announce(update.mutateAsync({ id: provider.id, changes: { is_default: isDefault } }), {
      onSuccess: () => toast.success(isDefault ? `${provider.name} is now the default` : `${provider.name} is no longer the default`, isDefault && !provider.enabled ? 'It is disabled: another provider answers until you enable it.' : undefined),
      onError: (error) => toast.error('Could not change the default', error),
    })
  const onDelete = async (provider: Provider) => {
    const ok = await confirm({
      title: `Delete “${provider.name}”?`,
      description: `The stored key is erased. Conversations and agents that name this provider are then answered by ${system ? 'the default provider of their user' : 'your default provider'}, or without one by a shared provider or the built-in demo.`,
      confirmLabel: 'Delete provider',
      tone: 'danger',
    })
    if (!ok) return
    announce(remove.mutateAsync(provider.id), { onSuccess: () => toast.success('Provider deleted'), onError: (error) => toast.error('Could not delete the provider', error) })
  }

  const columns: Column<Provider>[] = [
    {
      id: 'name',
      header: 'Provider',
      cell: (row) => (
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-1.5 font-medium text-fg">
            {row.demo ? DEMO_LABEL : row.name}
            {row.is_default ? <Badge tone="accent">Default</Badge> : null}
            {row.system && !row.demo ? <Badge tone="info">{row.shared ? 'Shared' : 'System'}</Badge> : null}
          </p>
          <p className="text-xs text-muted">{row.demo ? 'Built in. Scripted answers that never leave this server.' : (PROTOCOL_LABELS[row.protocol as 'openai' | 'anthropic'] ?? row.protocol)}</p>
        </div>
      ),
    },
    {
      id: 'endpoint',
      header: 'Request URL and key',
      hideBelow: 'md',
      cell: (row) =>
        row.demo ? (
          <span className="text-muted">No endpoint, no key</span>
        ) : row.editable ? (
          <div className="min-w-0">
            <p className="font-mono text-xs break-all">{row.request_url}</p>
            <p className="text-xs text-muted">{row.has_key ? `Key ${row.api_key_hint || 'stored'}` : 'No key'}</p>
          </div>
        ) : (
          <span className="text-muted">Managed by an administrator</span>
        ),
    },
    { id: 'model', header: 'Model', cell: (row) => (row.default_model ? <span className="font-mono text-xs break-all">{row.default_model}</span> : <span className="text-muted">Not set</span>) },
    {
      id: 'status',
      header: 'Status',
      cell: (row) => (
        <div className="flex flex-col items-start gap-0.5">
          {testingId === row.id ? (
            <span className="flex items-center gap-1.5 text-xs text-muted" role="status">
              <Spinner size={14} /> Testing…
            </span>
          ) : (
            statusBadge(row)
          )}
          {row.last_test_at ? (
            <span className="text-xs text-muted">
              <Time value={row.last_test_at} format="relative" />
            </span>
          ) : null}
        </div>
      ),
    },
  ]

  return (
    <>
      <Card
        title={system ? 'Shared model providers' : 'Model providers'}
        description={
          system
            ? 'Endpoints configured for everyone. Users can use them, never read them, and their use is metered against the daily token allowance.'
            : 'The endpoints AI features call. Where none is chosen, your default answers; without one, a shared provider or the built-in demo does.'
        }
        actions={
          <Button variant="primary" leftIcon={<PlusIcon size={14} />} onClick={() => setEditing('new')} disabled={presets.isPending}>
            Add provider
          </Button>
        }
        flush
      >
        {!system ? (
          <div className="px-4 py-3">
            <Callout tone="info" title="Prompts are sent to the endpoint you configure">
              AI features send your instructions together with account, position and market data to the provider that answers. Use endpoints whose terms you accept. Keys are stored encrypted and can never be read back.
            </Callout>
          </div>
        ) : null}
        {tested ? (
          <div className="flex flex-col gap-2 px-4 py-3">
            <div className="flex items-center justify-between gap-2">
              <p className="text-sm font-medium">Connection test: {tested.provider.name}</p>
              <Button size="sm" variant="ghost" onClick={() => setTested(null)}>
                Dismiss
              </Button>
            </div>
            <ConnectionReport result={tested.result} />
          </div>
        ) : null}
        <DataTable
          caption={system ? 'Shared model providers' : 'Model providers'}
          columns={columns}
          rows={providers.data}
          rowKey={(row) => row.id}
          loading={providers.isPending}
          error={providers.error}
          onRetry={() => void providers.refetch()}
          empty={<EmptyState title="No providers yet" description="Add an endpoint and a key to use a real model." action={<Button variant="primary" onClick={() => setEditing('new')}>Add provider</Button>} />}
          rowLabel={(row) => row.name}
          rowActions={(row) =>
            row.editable && !row.demo
              ? [
                  { label: 'Test connection', onSelect: () => runTest(row) },
                  ...(system ? [] : [{ label: 'Check capabilities', onSelect: () => { setChecking(row); capabilities.mutate(row.id) } }]),
                  { label: row.is_default ? 'Stop using as default' : 'Make default', onSelect: () => makeDefault(row, !row.is_default) },
                  { label: 'Edit', onSelect: () => setEditing(row) },
                  { label: 'Delete', tone: 'danger' as const, onSelect: () => void onDelete(row) },
                ]
              : []
          }
        />
      </Card>
      {editing !== null && presets.data ? (
        <ProviderForm
          scope={scope}
          presets={presets.data}
          provider={editing === 'new' ? null : editing}
          onCancel={() => setEditing(null)}
          onSaved={(saved) => {
            setEditing(null)
            runTest(saved)
          }}
        />
      ) : null}
      {editing !== null && presets.error ? <Callout tone="danger">{errorMessage(presets.error, 'The presets could not be loaded.')}</Callout> : null}
      {checking ? <CapabilityDialog provider={checking} report={capabilities.data ?? null} pending={capabilities.isPending} error={capabilities.error} onClose={() => { setChecking(null); capabilities.reset() }} /> : null}
    </>
  )
}
