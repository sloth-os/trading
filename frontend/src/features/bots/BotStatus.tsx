import { Badge, Time, type Tone } from '@/ui'

import type { DeploymentStatus } from './types'

const STATUS: Record<DeploymentStatus, { label: string; tone: Tone; hint: string }> = {
  active: { label: 'Active', tone: 'success', hint: 'Evaluates every completed bar and submits orders.' },
  paused: { label: 'Paused', tone: 'warning', hint: 'Does not evaluate. Open positions stay as they are.' },
  stopped: { label: 'Stopped', tone: 'neutral', hint: 'Ended by you.' },
  error: { label: 'Error', tone: 'danger', hint: 'Stopped itself after three failed runs in a row.' },
}

export function botStatusHint(status: DeploymentStatus): string {
  return STATUS[status]?.hint ?? ''
}

export function BotStatusBadge({ status }: { status: DeploymentStatus }) {
  const meta = STATUS[status] ?? STATUS.stopped
  return (
    <Badge tone={meta.tone} icon title={meta.hint}>
      {meta.label}
    </Badge>
  )
}

/**
 * The session of a daily bar. Its key is midnight UTC, a label rather than a moment: shown as an instant it
 * would fall on the previous day west of Greenwich.
 */
export function BarDay({ value }: { value: string }) {
  return <Time value={value.slice(0, 10)} />
}
