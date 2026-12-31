/** The strategy library: the user's strategies, the shipped templates and the public gallery. */
import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useDebounce } from '@/lib/hooks'
import { useKept } from '@/lib/kept'
import { announce } from '@/lib/mutations'
import { Badge, Button, Card, Checkbox, CodeBlock, DataTable, Dialog, EmptyState, ErrorState, Input, PageHeader, PlusIcon, SearchIcon, Skeleton, Tabs, Time, useConfirm, useCursorPagination, useToast, type Column } from '@/ui'

import { MAYBE_CREATED, useGallery, useStrategies, useStrategyMutations, useTemplates } from './api'
import { specToText } from './spec'
import type { GalleryStrategy, Strategy, StrategySpec, Template } from './types'

type Tab = 'mine' | 'templates' | 'gallery'

const CATEGORY: Record<string, string> = { trend: 'Trend', mean_reversion: 'Mean reversion', breakout: 'Breakout', rotation: 'Rotation', allocation: 'Allocation' }

export function categoryLabel(category: string): string {
  return CATEGORY[category] ?? category.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

function modeLabel(spec: StrategySpec): string {
  return spec.mode === 'rebalance' ? 'Rebalance' : 'Signals'
}

function UniverseSummary({ spec }: { spec: StrategySpec }) {
  const universe = Array.isArray(spec.universe) ? spec.universe : []
  if (universe.length === 0) return <span className="text-muted">None</span>
  const shown = universe.slice(0, 3).join(', ')
  return (
    <span className="font-mono text-xs" title={universe.join(', ')}>
      {shown}
      {universe.length > 3 ? ` +${universe.length - 3}` : ''}
    </span>
  )
}

function MyStrategies() {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const [query, setQuery] = useKept('strategies: search', '')
  const [includeArchived, setIncludeArchived] = useKept('strategies: archived', false)
  const q = useDebounce(query.trim(), 300)
  const pager = useCursorPagination('strategies', 25)
  const strategies = useStrategies({ q, includeArchived, cursor: pager.cursor, limit: pager.limit })
  const { update, fork, remove } = useStrategyMutations()
  const filtered = q !== '' || includeArchived

  const columns: Column<Strategy>[] = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => (
        <div className="min-w-0">
          <Link to={`/strategies/${row.id}`} className="font-medium text-accent-text hover:underline">
            {row.name}
          </Link>
          {row.archived ? (
            <Badge tone="warning" className="ml-2">
              Archived
            </Badge>
          ) : null}
          {row.visibility === 'public' ? (
            <Badge tone="info" className="ml-2">
              Public
            </Badge>
          ) : null}
          {row.description ? <p className="line-clamp-1 max-w-xl text-xs text-muted">{row.description}</p> : null}
        </div>
      ),
    },
    { id: 'mode', header: 'Mode', cell: (row) => modeLabel(row.spec as StrategySpec), hideBelow: 'md' },
    { id: 'universe', header: 'Universe', cell: (row) => <UniverseSummary spec={row.spec as StrategySpec} />, hideBelow: 'lg' },
    {
      id: 'tags',
      header: 'Tags',
      hideBelow: 'lg',
      cell: (row) =>
        row.tags.length === 0 ? (
          <span className="text-muted">—</span>
        ) : (
          <span className="flex flex-wrap gap-1">
            {row.tags.map((tag) => (
              <Badge key={tag}>{tag}</Badge>
            ))}
          </span>
        ),
    },
    { id: 'version', header: 'Version', align: 'right', cell: (row) => <span className="tnum">{row.version}</span> },
    { id: 'updated', header: 'Updated', cell: (row) => <Time value={row.updated_at} format="relative" />, nowrap: true },
  ]

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <div className="w-full max-w-xs">
          <Input
            aria-label="Search my strategies"
            placeholder="Search by name"
            prefix={<SearchIcon size={14} />}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value)
              pager.reset()
            }}
          />
        </div>
        <Checkbox
          label="Show archived"
          checked={includeArchived}
          onCheckedChange={(checked) => {
            setIncludeArchived(checked)
            pager.reset()
          }}
        />
      </div>
      <Card flush>
        <DataTable
          caption="My strategies"
          columns={columns}
          rows={strategies.data?.items}
          rowKey={(row) => row.id}
          loading={strategies.isPending}
          refreshing={strategies.isFetching && !strategies.isPending}
          error={strategies.error}
          onRetry={() => void strategies.refetch()}
          pagination={pager.bind(strategies.data, strategies.isFetching)}
          empty={
            filtered ? (
              <EmptyState compact title="No strategy matches" description="Change the search or show archived strategies." />
            ) : (
              <EmptyState
                title="No strategies yet"
                description="A strategy is a document of rules, never code. Start from a template, or write one from scratch."
                action={
                  <div className="flex flex-wrap justify-center gap-2">
                    <Button asChild variant="primary">
                      <Link to="/strategies?tab=templates">Browse templates</Link>
                    </Button>
                    <Button asChild>
                      <Link to="/strategies/new">Start from scratch</Link>
                    </Button>
                  </div>
                }
              />
            )
          }
          rowLabel={(row) => row.name}
          rowActions={(row) => [
            { label: 'Open', onSelect: () => void navigate(`/strategies/${row.id}`) },
            { label: 'Run backtest', onSelect: () => void navigate(`/backtests/new?strategy=${row.id}`) },
            {
              label: 'Fork',
              onSelect: () =>
                announce(fork.mutateAsync({ id: row.id }), { onSuccess: (copy) => toast.success('Strategy forked', `${copy.name} was added to your library.`), onError: (error) => toast.error('Could not fork the strategy', error, MAYBE_CREATED) }),
            },
            {
              label: row.archived ? 'Restore from archive' : 'Archive',
              onSelect: () =>
                announce(update.mutateAsync({ id: row.id, changes: { archived: !row.archived } }), { onSuccess: () => toast.success(row.archived ? 'Strategy restored' : 'Strategy archived'), onError: (error) => toast.error('Could not change the strategy', error) }),
            },
            {
              label: 'Delete',
              tone: 'danger',
              onSelect: async () => {
                const ok = await confirm({
                  title: `Delete ${row.name}?`,
                  description: 'The strategy and its version history are removed. Backtests, optimizations and bots keep their own copy of the spec.',
                  confirmLabel: 'Delete strategy',
                  tone: 'danger',
                })
                if (ok) announce(remove.mutateAsync(row.id), { onSuccess: () => toast.success('Strategy deleted'), onError: (error) => toast.error('Could not delete the strategy', error) })
              },
            },
          ]}
        />
      </Card>
    </div>
  )
}

function Templates() {
  const navigate = useNavigate()
  const toast = useToast()
  const templates = useTemplates()
  const { create } = useStrategyMutations()
  const [pendingKey, setPendingKey] = useState<string | null>(null)
  const use = (template: Template) => {
    setPendingKey(template.key)
    announce(create.mutateAsync({ template: template.key }, { onSuccess: (strategy) => void navigate(`/strategies/${strategy.id}`), onSettled: () => setPendingKey(null) }), {
      onSuccess: (strategy) => toast.success('Strategy created from the template', `${strategy.name} is in your library.`),
      onError: (error) => toast.error('Could not create the strategy', error, MAYBE_CREATED),
    })
  }
  if (templates.isPending) {
    return (
      <div role="status" aria-label="Loading templates" className="grid gap-3 md:grid-cols-2 page-xl:grid-cols-3">
        {Array.from({ length: 6 }, (_, index) => (
          <Skeleton key={index} className="h-40 w-full" />
        ))}
      </div>
    )
  }
  if (!templates.data) return <ErrorState error={templates.error} title="Could not load the templates" onRetry={() => void templates.refetch()} />
  if (templates.data.length === 0) return <EmptyState title="No templates" description="This installation ships no strategy templates. Start from scratch instead." />
  return (
    <ul className="grid gap-3 md:grid-cols-2 page-xl:grid-cols-3" aria-label="Templates">
      {templates.data.map((template) => {
        const spec = template.spec as StrategySpec
        return (
          <li key={template.key}>
            <Card as="article" className="flex h-full flex-col" aria-label={template.title}>
              <div className="flex h-full flex-col gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold text-fg">{template.title}</h3>
                  <Badge tone="info">{categoryLabel(template.category)}</Badge>
                  <Badge>{modeLabel(spec)}</Badge>
                </div>
                <p className="flex-1 text-sm text-muted">{template.summary}</p>
                <p className="text-xs text-subtle">
                  Default universe: <UniverseSummary spec={spec} />
                </p>
                <div>
                  <Button variant="primary" size="sm" loading={pendingKey === template.key} disabled={pendingKey !== null && pendingKey !== template.key} onClick={() => use(template)} aria-label={`Use template ${template.title}`}>
                    Use template
                  </Button>
                </div>
              </div>
            </Card>
          </li>
        )
      })}
    </ul>
  )
}

function Gallery() {
  const navigate = useNavigate()
  const toast = useToast()
  const [query, setQuery] = useKept('gallery: search', '')
  const q = useDebounce(query.trim(), 300)
  const pager = useCursorPagination('gallery', 25)
  const gallery = useGallery({ q, cursor: pager.cursor, limit: pager.limit })
  const { fork } = useStrategyMutations()
  const [preview, setPreview] = useState<GalleryStrategy | null>(null)
  const forkIt = (entry: GalleryStrategy) =>
    announce(fork.mutateAsync({ id: entry.id }, { onSuccess: (copy) => void navigate(`/strategies/${copy.id}`) }), {
      onSuccess: (copy) => toast.success('Strategy forked', `${copy.name} is now in your library.`),
      onError: (error) => toast.error('Could not fork the strategy', error, MAYBE_CREATED),
    })
  const columns: Column<GalleryStrategy>[] = [
    {
      id: 'name',
      header: 'Name',
      cell: (row) => (
        <div className="min-w-0">
          <span className="font-medium text-fg">{row.name}</span>
          {row.description ? <p className="line-clamp-2 max-w-xl text-xs text-muted">{row.description}</p> : null}
        </div>
      ),
    },
    { id: 'author', header: 'Author', cell: (row) => row.author },
    { id: 'mode', header: 'Mode', cell: (row) => modeLabel(row.spec as StrategySpec), hideBelow: 'md' },
    { id: 'universe', header: 'Universe', cell: (row) => <UniverseSummary spec={row.spec as StrategySpec} />, hideBelow: 'lg' },
    { id: 'updated', header: 'Updated', cell: (row) => <Time value={row.updated_at} format="relative" />, nowrap: true, hideBelow: 'md' },
  ]
  return (
    <div className="flex flex-col gap-3">
      <div className="w-full max-w-xs">
        <Input
          aria-label="Search the gallery"
          placeholder="Search by name"
          prefix={<SearchIcon size={14} />}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value)
            pager.reset()
          }}
        />
      </div>
      <Card flush>
        <DataTable
          caption="Public gallery"
          columns={columns}
          rows={gallery.data?.items}
          rowKey={(row) => row.id}
          loading={gallery.isPending}
          refreshing={gallery.isFetching && !gallery.isPending}
          error={gallery.error}
          onRetry={() => void gallery.refetch()}
          pagination={pager.bind(gallery.data, gallery.isFetching)}
          empty={
            q !== '' ? (
              <EmptyState compact title="No strategy matches" description="Try a shorter search." />
            ) : (
              <EmptyState title="The gallery is empty" description="Nobody has shared a strategy yet. To share one of yours, open it and turn on “Share in the public gallery” in its settings." />
            )
          }
          rowLabel={(row) => row.name}
          rowActions={(row) => [
            { label: 'Preview', onSelect: () => setPreview(row) },
            { label: 'Fork into my library', onSelect: () => forkIt(row) },
          ]}
        />
      </Card>
      <Dialog
        open={preview !== null}
        onOpenChange={(open) => {
          if (!open) setPreview(null)
        }}
        size="lg"
        title={preview?.name ?? 'Strategy'}
        description={preview ? `Shared by ${preview.author} · version ${preview.version}` : undefined}
        footer={
          <>
            <Button onClick={() => setPreview(null)}>Close</Button>
            <Button variant="primary" loading={fork.isPending} onClick={() => preview && forkIt(preview)}>
              Fork into my library
            </Button>
          </>
        }
      >
        {preview ? (
          <div className="flex flex-col gap-3">
            {preview.description ? <p className="text-sm whitespace-pre-wrap text-fg">{preview.description}</p> : null}
            <CodeBlock title="Spec" language="json" code={specToText(preview.spec as StrategySpec)} maxHeight="24rem" />
          </div>
        ) : null}
      </Dialog>
    </div>
  )
}

export function StrategiesPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const requested = searchParams.get('tab')
  const tab: Tab = requested === 'templates' || requested === 'gallery' ? requested : 'mine'
  return (
    <>
      <PageHeader
        title="Strategies"
        description="Strategies are documents: rules in a small expression language, never code. The same document drives backtests, replay worlds and bots."
        actions={
          <Button asChild variant="primary" leftIcon={<PlusIcon size={14} />}>
            <Link to="/strategies/new">New strategy</Link>
          </Button>
        }
      />
      <Tabs<Tab>
        aria-label="Strategy library"
        value={tab}
        onValueChange={(next) => setSearchParams(next === 'mine' ? {} : { tab: next }, { replace: true })}
        tabs={[
          { value: 'mine', label: 'My strategies', content: <MyStrategies /> },
          { value: 'templates', label: 'Templates', content: <Templates /> },
          { value: 'gallery', label: 'Public gallery', content: <Gallery /> },
        ]}
      />
    </>
  )
}
