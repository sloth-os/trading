/** Status of a job-backed run (backtest, optimization): a badge, and a progress bar while it runs. */
import { formatPercent } from '@/lib/format'
import { Badge, Callout, Spinner, type Tone } from '@/ui'

import type { RunStatus } from './types'

const STATUS: Record<RunStatus, { label: string; tone: Tone }> = {
  queued: { label: 'Queued', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  done: { label: 'Done', tone: 'success' },
  failed: { label: 'Failed', tone: 'danger' },
  canceled: { label: 'Canceled', tone: 'warning' },
}

export function statusLabel(status: RunStatus): string {
  return STATUS[status]?.label ?? status
}

export function RunStatusBadge({ status, progress }: { status: RunStatus; progress?: number }) {
  const meta = STATUS[status] ?? STATUS.queued
  return (
    <Badge tone={meta.tone} icon={status === 'done' || status === 'failed' || status === 'canceled'}>
      {meta.label}
      {status === 'running' && progress !== undefined ? ` ${formatPercent(progress, { decimals: 0 })}` : ''}
    </Badge>
  )
}

export interface RunProgressProps {
  status: RunStatus
  progress: number
  /** What is running: "Backtest", "Optimization". */
  noun: string
  error?: string
  /** Shown while the run is waiting or working. */
  hint?: string
}

/** The body of a result page while there is no result: progress, or why there will be none. */
export function RunProgress({ status, progress, noun, error, hint }: RunProgressProps) {
  if (status === 'failed') {
    return (
      <Callout tone="danger" title={`${noun} failed`}>
        {error || 'The run ended with an error.'}
      </Callout>
    )
  }
  if (status === 'canceled') {
    return (
      <Callout tone="warning" title={`${noun} canceled`}>
        {error || 'The run was stopped before it finished. No result was stored.'}
      </Callout>
    )
  }
  if (status === 'done') return null
  const fraction = Math.min(1, Math.max(0, progress))
  const label = status === 'queued' ? 'Waiting for a free worker' : `${noun} running`
  return (
    <div className="rounded-lg border border-line bg-surface p-4 shadow-sm">
      <p className="mb-2 flex items-center gap-2 text-sm font-medium text-fg">
        <Spinner size={14} /> {label}
        <span className="tnum text-muted">{status === 'running' ? formatPercent(fraction, { decimals: 0 }) : ''}</span>
      </p>
      <div role="progressbar" aria-label={`${noun} progress`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)} className="h-2 w-full overflow-hidden rounded-full bg-surface-2">
        <div className="h-full rounded-full bg-accent transition-[width] duration-300 motion-reduce:transition-none" style={{ width: `${fraction * 100}%` }} />
      </div>
      <p className="mt-2 text-xs text-muted">{hint ?? 'You can leave this page: the run continues on the server and the result stays at this address.'}</p>
    </div>
  )
}
