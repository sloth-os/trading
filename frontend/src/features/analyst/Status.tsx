import { Badge, type Tone } from '@/ui'

import type { Analysis } from './api'

const STATUS: Record<Analysis['status'], { label: string; tone: Tone }> = {
  queued: { label: 'Queued', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  done: { label: 'Done', tone: 'success' },
  failed: { label: 'Failed', tone: 'danger' },
  refused: { label: 'Declined by the model', tone: 'warning' },
}

export function AnalysisStatusBadge({ status }: { status: Analysis['status'] }) {
  const info = STATUS[status] ?? { label: status, tone: 'neutral' as const }
  return (
    <Badge tone={info.tone} icon={status === 'done' || status === 'failed' || status === 'refused'}>
      {info.label}
    </Badge>
  )
}

/** Whether the analysis was written by the scripted demo (recorded with its usage). */
export function isDemoAnalysis(analysis: Pick<Analysis, 'usage' | 'model'>): boolean {
  const provider = (analysis.usage as { provider?: { demo?: unknown } }).provider
  return provider?.demo === true || analysis.model === 'demo'
}
