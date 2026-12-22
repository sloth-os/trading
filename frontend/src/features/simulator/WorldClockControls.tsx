/**
 * The clock of a replay world: the simulated time and the four ways to advance it (step, play at a speed,
 * pause, run to a date). The live world follows the wall clock and has no controls.
 */
import { useState } from 'react'

import { errorMessage, isApiError } from '@/lib/api'
import { cn } from '@/lib/cn'
import { Badge, Button, Callout, ClockIcon, DateInput, ErrorState, Field, NumberInput, PauseIcon, PlayIcon, RefreshFailed, Select, Skeleton, Time, type Tone } from '@/ui'

import type { World } from '../trade/types'
import { useWorld, useWorldClock } from './api'

export const SPEED_OPTIONS = [
  { value: '0.5', label: '1 day every 2 seconds' },
  { value: '1', label: '1 day per second' },
  { value: '2', label: '2 days per second' },
  { value: '5', label: '5 days per second' },
  { value: '10', label: '10 days per second' },
] as const

const STATUS: Record<World['status'], { label: string; tone: Tone }> = {
  paused: { label: 'Paused', tone: 'neutral' },
  running: { label: 'Playing', tone: 'info' },
  finished: { label: 'Finished', tone: 'warning' },
}

export const MAX_STEPS = 260

export interface WorldClockControlsProps {
  worldId: number | null
  /** One row without the heading (above a page). */
  compact?: boolean
  className?: string
}

function nearestSpeed(speed: number): string {
  let best: string = SPEED_OPTIONS[1].value
  let distance = Infinity
  for (const option of SPEED_OPTIONS) {
    const d = Math.abs(Number(option.value) - speed)
    if (d < distance) {
      distance = d
      best = option.value
    }
  }
  return best
}

/** Keyed by world: the entered values and the outcome of the last command belong to one clock. */
export function WorldClockControls(props: WorldClockControlsProps) {
  return <ClockControls key={props.worldId} {...props} />
}

function ClockControls({ worldId, compact = false, className }: WorldClockControlsProps) {
  const query = useWorld(worldId)
  const clock = useWorldClock(worldId)
  const [steps, setSteps] = useState('5')
  const [speed, setSpeed] = useState<string | null>(null)
  const [target, setTarget] = useState('')
  const world = query.data

  if (worldId === null) return null
  if (query.isPending) return <Skeleton className={cn('h-14 w-full', className)} />
  if (!world) return <ErrorState error={query.error} title="Could not load the world clock" onRetry={() => void query.refetch()} compact className={className} />
  if (world.kind === 'live') return null

  const busy = clock.step.isPending || clock.play.isPending || clock.pause.isPending || clock.runTo.isPending
  const running = world.status === 'running'
  const finished = world.status === 'finished'
  const locked = !world.can_control || finished
  const stepCount = Number.parseInt(steps, 10)
  const stepsValid = Number.isInteger(stepCount) && stepCount >= 1 && stepCount <= MAX_STEPS
  const today = world.last_session ?? world.now_ts.slice(0, 10)
  const targetValid = target !== '' && target > today && (world.end === null || target <= world.end)
  const selectedSpeed = speed ?? nearestSpeed(world.speed)
  const failure = clock.step.error ?? clock.play.error ?? clock.pause.error ?? clock.runTo.error
  const lastStep = clock.step.data

  const reset = () => {
    clock.step.reset()
    clock.play.reset()
    clock.pause.reset()
    clock.runTo.reset()
  }

  return (
    <section aria-label={`Clock of ${world.name}`} className={cn('rounded-lg border border-line bg-surface shadow-sm', compact ? 'p-3' : 'p-4', className)}>
      <RefreshFailed queries={[query]} className="mb-2" />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <div className="flex min-w-0 items-center gap-2">
          <ClockIcon size={16} className="shrink-0 text-muted" />
          <div className="min-w-0">
            <div className="text-xs text-muted">Simulated time{compact ? ` in ${world.name}` : ''}</div>
            <div className="flex flex-wrap items-center gap-2 text-sm font-semibold" aria-live="polite">
              <Time value={world.now_ts} world />
              <Badge tone={STATUS[world.status].tone}>{STATUS[world.status].label}</Badge>
            </div>
          </div>
        </div>

        {world.can_control ? (
          <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
            <div className="flex items-end gap-1.5">
              <Button onClick={() => (reset(), clock.step.mutate(1))} disabled={locked || running || busy} loading={clock.step.isPending && clock.step.variables === 1}>
                Step 1 day
              </Button>
              <Field label="Days" hideLabel className="w-16">
                <NumberInput value={steps} onValueChange={setSteps} maxDecimals={0} min="1" max={String(MAX_STEPS)} step="1" numeric disabled={locked || running} aria-label="Number of days to step" />
              </Field>
              <Button onClick={() => (reset(), clock.step.mutate(stepCount))} disabled={locked || running || busy || !stepsValid} loading={clock.step.isPending && clock.step.variables !== 1}>
                Step {stepsValid ? stepCount : ''} days
              </Button>
            </div>

            <div className="flex items-end gap-1.5">
              <Field label="Speed" hideLabel className="w-44">
                <Select
                  aria-label="Play speed"
                  value={selectedSpeed}
                  onValueChange={(next) => {
                    setSpeed(next)
                    if (running) clock.play.mutate(Number(next))
                  }}
                  options={SPEED_OPTIONS}
                  disabled={locked}
                />
              </Field>
              {running ? (
                <Button variant="primary" leftIcon={<PauseIcon size={14} />} onClick={() => (reset(), clock.pause.mutate())} loading={clock.pause.isPending} disabled={!world.can_control}>
                  Pause
                </Button>
              ) : (
                <Button variant="primary" leftIcon={<PlayIcon size={14} />} onClick={() => (reset(), clock.play.mutate(Number(selectedSpeed)))} loading={clock.play.isPending} disabled={locked || busy}>
                  Play
                </Button>
              )}
            </div>

            <div className="flex items-end gap-1.5">
              <Field label="Run to date" hideLabel className="w-36">
                <DateInput aria-label="Run to date" value={target} onValueChange={setTarget} min={today} max={world.end ?? undefined} disabled={locked || running} />
              </Field>
              <Button onClick={() => (reset(), clock.runTo.mutate(target))} disabled={locked || running || busy || !targetValid} loading={clock.runTo.isPending}>
                Run to date
              </Button>
            </div>
          </div>
        ) : (
          <p className="text-xs text-muted">{world.competition_id === null ? 'This world is advanced by its owner.' : 'The organizer of the competition moves this clock.'}</p>
        )}
      </div>

      {finished ? (
        <p className="mt-2 text-xs text-muted">
          This world reached its end{world.end ? ` (${world.end})` : ''}. {world.competition_id === null ? 'Create a new world to keep practising.' : 'The competition is over.'}
        </p>
      ) : null}
      {lastStep && !failure && lastStep.at_present ? <p className="mt-2 text-xs text-muted">The world caught up with the present: there is no later market data yet.</p> : null}
      {failure ? (
        <Callout tone="danger" title="The clock did not move" className="mt-3">
          {errorMessage(failure)}
          {isApiError(failure) ? (
            <span className="mt-1 block text-xs text-muted">
              Code: <code>{failure.code}</code>
            </span>
          ) : null}
        </Callout>
      ) : null}
    </section>
  )
}
