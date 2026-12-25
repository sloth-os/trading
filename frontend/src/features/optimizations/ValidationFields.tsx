/** How the search is checked on unseen data: one held-out period, or a walk-forward analysis with its windows. */
import { counted, formatNumber } from '@/lib/format'
import { Callout, Card, ErrorState, Field, NumberInput, RadioGroup, Select } from '@/ui'

import type { SearchErrors, SearchState } from './search'
import type { OptimizationPlan } from './types'

const count = (value: number) => formatNumber(value, { decimals: 0 })

export interface PlanState {
  plan: OptimizationPlan | undefined
  /** The numbers belong to an earlier state of the form. */
  counting: boolean
  error: unknown
}

/** The size of the analysis in one sentence, or why it cannot run. */
export function PlanSummary({ plan, counting, error }: PlanState) {
  if (error) return <ErrorState compact error={error} title="The windows could not be counted" />
  if (!plan) return <p className="text-sm text-muted">{counting ? 'Counting the windows…' : 'Complete the strategy, the ranges and the test conditions to see the number of windows.'}</p>
  if (plan.problem) {
    return (
      <Callout tone="warning" title={plan.problem === 'walk_forward_too_large' ? 'Too many backtests' : 'The period is too short'}>
        {plan.message}
      </Callout>
    )
  }
  return (
    <p className={counting ? 'text-sm text-muted' : 'text-sm text-fg'}>
      <strong>{counted(plan.windows, 'window')}</strong> in {counted(plan.sessions, 'session')}, {counted(plan.trials_per_window, 'parameter set')} each: <strong>{counted(plan.runs, 'backtest')}</strong> of at most {count(plan.max_runs)}.
      {plan.unused_sessions > 0 ? ` ${plan.unused_sessions === 1 ? 'The last session is' : `The last ${counted(plan.unused_sessions, 'session')} are`} too few for another test part and stay unused.` : ''}
      {plan.windows < 5 ? ' Fewer than five windows say little: use a longer period or shorter parts.' : ''}
    </p>
  )
}

export function ValidationFields({ search, onChange, errors, plan }: { search: SearchState; onChange: (patch: Partial<SearchState>) => void; errors: SearchErrors; plan: PlanState }) {
  const walkForward = search.validation === 'walk_forward'
  return (
    <Card title="Check on unseen data" description="A search always finds something that looks good on the data it was allowed to see. What counts is how the choice does afterwards.">
      <div className="flex flex-col gap-4">
        <RadioGroup
          aria-label="Check on unseen data"
          value={search.validation}
          onValueChange={(validation) => onChange({ validation })}
          options={[
            { value: 'holdout', label: 'Held-out period', description: 'One search on the first part of the period, one test on the rest. Quick, but a single test can be luck.' },
            { value: 'walk_forward', label: 'Walk-forward analysis', description: 'Search, trade the next weeks with the best set, move on and search again. Shows whether repeating the search over the years would have paid off.' },
          ]}
        />
        {walkForward ? (
          <>
            <div className="grid gap-3 md:grid-cols-3">
              <Field label="Training part, sessions" hint="What the search may see. A year has about 252 sessions (365 for crypto)." error={errors.trainBars}>
                <NumberInput value={search.trainBars} maxDecimals={0} onValueChange={(trainBars) => onChange({ trainBars })} />
              </Field>
              <Field label="Test part, sessions" hint="How long the chosen set trades before the next search." error={errors.testBars}>
                <NumberInput value={search.testBars} maxDecimals={0} onValueChange={(testBars) => onChange({ testBars })} />
              </Field>
              <Field label="Training window" hint={search.windowStart === 'rolling' ? 'Always the most recent sessions: adapts to a changing market.' : 'Always from the start of the period: grows and changes slowly.'}>
                <Select
                  value={search.windowStart}
                  onValueChange={(windowStart) => onChange({ windowStart })}
                  options={[
                    { value: 'rolling', label: 'Rolling: moves along' },
                    { value: 'anchored', label: 'Anchored: starts at the beginning' },
                  ]}
                />
              </Field>
            </div>
            <div role="status" aria-label="Size of the analysis">
              <PlanSummary {...plan} />
            </div>
          </>
        ) : (
          <div className="grid gap-3 md:grid-cols-2 page-lg:grid-cols-3">
            <Field label="Held out for the out-of-sample test" hint="The last part of the period, never used for choosing." error={errors.oosPct}>
              <NumberInput value={search.oosPct} maxDecimals={1} suffix="%" onValueChange={(oosPct) => onChange({ oosPct })} />
            </Field>
          </div>
        )}
      </div>
    </Card>
  )
}
