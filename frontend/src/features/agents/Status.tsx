import { Badge, type Tone } from '@/ui'

import type { AgentStatus, RunStatus } from './api'

const AGENT_STATUS: Record<AgentStatus, { label: string; tone: Tone }> = {
  active: { label: 'Active', tone: 'success' },
  paused: { label: 'Paused', tone: 'neutral' },
  stopped: { label: 'Stopped', tone: 'neutral' },
  error: { label: 'Paused after errors', tone: 'danger' },
}

export function AgentStatusBadge({ status }: { status: AgentStatus }) {
  const info = AGENT_STATUS[status] ?? { label: status, tone: 'neutral' as const }
  return (
    <Badge tone={info.tone} icon={status === 'active' || status === 'error'}>
      {info.label}
    </Badge>
  )
}

const RUN_STATUS: Record<RunStatus, { label: string; tone: Tone }> = {
  running: { label: 'Running', tone: 'info' },
  done: { label: 'Done', tone: 'success' },
  failed: { label: 'Failed', tone: 'danger' },
  refused: { label: 'Declined by the model', tone: 'warning' },
  skipped: { label: 'Skipped', tone: 'neutral' },
  canceled: { label: 'Canceled', tone: 'neutral' },
}

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const info = RUN_STATUS[status] ?? { label: status, tone: 'neutral' as const }
  return (
    <Badge tone={info.tone} icon={status === 'done' || status === 'failed' || status === 'refused'}>
      {info.label}
    </Badge>
  )
}

export const TRIGGERS: Record<string, string> = { schedule: 'Schedule', manual: 'Run now', replay: 'Replay step' }

export const AUTONOMY: Record<string, { label: string; description: string }> = {
  propose: { label: 'Propose', description: 'The agent writes trade proposals. Nothing is traded until you approve each one.' },
  execute: { label: 'Execute', description: 'The agent places simulated orders by itself, inside its risk limits, without asking.' },
}
