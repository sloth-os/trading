/** Version history of a strategy: every spec change is an immutable version that can be loaded again. */
import { Badge, Button, Drawer, EmptyState, ErrorState, SkeletonText, Time, type Tone } from '@/ui'

import { useVersions } from './api'
import type { StrategySpec, StrategyVersion } from './types'

const SOURCE: Record<StrategyVersion['source'], { label: string; tone: Tone }> = {
  user: { label: 'Edited', tone: 'neutral' },
  ai: { label: 'AI builder', tone: 'accent' },
  template: { label: 'Template', tone: 'info' },
  fork: { label: 'Fork', tone: 'info' },
  optimizer: { label: 'Optimizer', tone: 'success' },
}

export interface VersionHistoryProps {
  strategyId: number
  currentVersion: number
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Put a version's spec into the editor (saving it creates a new version). */
  onLoad: (version: number, spec: StrategySpec) => void
}

export function VersionHistory({ strategyId, currentVersion, open, onOpenChange, onLoad }: VersionHistoryProps) {
  const versions = useVersions(strategyId, { enabled: open })
  const items = versions.versions
  return (
    <Drawer open={open} onOpenChange={onOpenChange} title="Version history" description="Each saved change of the spec is a version. Backtests and bots keep pointing at the version they used.">
      {versions.isPending ? (
        <SkeletonText lines={6} />
      ) : versions.error && items.length === 0 ? (
        <ErrorState compact error={versions.error} title="Could not load the versions" onRetry={() => void versions.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState compact title="No versions yet" />
      ) : (
        <ol className="flex flex-col divide-y divide-line" aria-label="Versions">
          {items.map((version) => {
            const source = SOURCE[version.source] ?? SOURCE.user
            return (
              <li key={version.version} className="flex items-start justify-between gap-3 py-3 first:pt-0">
                <div className="min-w-0">
                  <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-fg">
                    Version {version.version}
                    <Badge tone={source.tone}>{source.label}</Badge>
                    {version.version === currentVersion ? <Badge tone="success">Current</Badge> : null}
                  </p>
                  <p className="text-sm break-words text-muted">{version.note || 'No note'}</p>
                  <p className="text-xs text-subtle">
                    <Time value={version.created_at} />
                  </p>
                </div>
                <Button
                  size="sm"
                  onClick={() => {
                    onLoad(version.version, version.spec as StrategySpec)
                    onOpenChange(false)
                  }}
                  aria-label={`Load version ${version.version} into the editor`}
                >
                  Load into editor
                </Button>
              </li>
            )
          })}
        </ol>
      )}
      {versions.error && items.length > 0 ? <ErrorState compact error={versions.error} title="Could not load all versions" onRetry={() => void (versions.isFetchNextPageError ? versions.fetchNextPage() : versions.refetch())} /> : null}
      {versions.hasNextPage && !versions.error ? (
        <Button className="mt-3" loading={versions.isFetchingNextPage} onClick={() => void versions.fetchNextPage()}>
          Show older versions
        </Button>
      ) : null}
    </Drawer>
  )
}
