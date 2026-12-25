/**
 * Writes a parameter set of a search into its strategy as a new version. When the strategy has changed since the
 * search, the person chooses which rules get the values and sees what the searched ones would undo.
 */
import { useState } from 'react'
import { useNavigate } from 'react-router'

import { isApiError } from '@/lib/api'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Dialog, ErrorState, Field, Input, RadioGroup, Skeleton, useToast } from '@/ui'

import { MAYBE_CREATED, useStrategy } from '../strategies/api'
import { pathLabel, specChanges, valueText } from '../strategies/spec'
import type { StrategySpec } from '../strategies/types'
import { useOptimizationMutations } from './api'
import { paramsLabel } from './search'
import type { OptimizationDetail, Trial } from './types'

const MAYBE_SAVED = 'The parameters may have been saved. Look at the versions of the strategy before you save them again.'

export interface ApplyTarget {
  rank: number
  trial: Trial
}

export interface ApplyDialogProps {
  optimization: OptimizationDetail
  target: ApplyTarget
  onClose: () => void
}

/** Rendered only while it is open. */
export function ApplyDialog({ optimization, target, onClose }: ApplyDialogProps) {
  const navigate = useNavigate()
  const toast = useToast()
  const whenGone = useWhenGone()
  const { apply } = useOptimizationMutations()
  const strategy = useStrategy(optimization.strategy_id, { watch: true })
  const [note, setNote] = useState('')
  const [choice, setChoice] = useState<'current' | 'searched'>('current')

  const deleted = optimization.strategy_id === null || (isApiError(strategy.error) && strategy.error.isNotFound)
  const present = deleted ? undefined : strategy.data
  const params = target.trial.params
  const defaultNote = `Optimizer: ${paramsLabel(params)}`
  // The values of the set are written in both cases: they are no difference.
  const changes = present ? specChanges(present.spec, optimization.spec).filter(({ path }) => !Object.keys(params).some((name) => path === `$.params.${name}.value`)) : []
  const missing = present ? Object.keys(params).filter((name) => !(name in ((present.spec as StrategySpec).params ?? {}))) : []
  const base = changes.length > 0 && missing.length === 0 ? choice : 'searched'
  const searched = optimization.strategy_version ? `version ${optimization.strategy_version}` : 'an earlier version'

  const unsure = deleted ? MAYBE_CREATED : MAYBE_SAVED

  const save = () => {
    if (apply.isPending || (!deleted && !present)) return
    announce(apply.mutateAsync({ id: optimization.id, params, base, note: (note.trim() || defaultNote).slice(0, 300) }, { onSuccess: onClose }), {
      onSuccess: (saved) => {
        toast.toast({ tone: 'success', title: `Saved as version ${saved.version} of ${saved.name}`, description: 'The optimizer never changes a strategy on its own: this version was created by you.', action: { label: 'Open strategy', onClick: () => void navigate(`/strategies/${saved.id}`) } })
      },
      onError: whenGone((error) => toast.error('Could not save the parameters', error, unsure)),
    })
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Apply this parameter set?"
      description={deleted ? 'The strategy of this optimization was deleted: a new strategy is created with these values.' : 'The values are written into the strategy as a new version. Earlier versions stay in its history, and running bots keep the version they were deployed with.'}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="apply-parameters" loading={apply.isPending} disabled={!deleted && !present}>
            {deleted ? 'Create strategy' : 'Create new version'}
          </Button>
        </>
      }
    >
      <form
        id="apply-parameters"
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault()
          save()
        }}
      >
        <p className="text-sm text-fg">
          Rank {target.rank + 1}: <span className="font-mono">{paramsLabel(params)}</span>
        </p>
        {deleted ? null : !present && strategy.error ? (
          <ErrorState compact error={strategy.error} title="Could not read the strategy" onRetry={() => void strategy.refetch()} />
        ) : !present ? (
          <Skeleton className="h-16 w-full" />
        ) : changes.length > 0 ? (
          <>
            <Field label="Rules of the new version" hint={`The search ran on ${searched}. The strategy has changed since: it is at version ${present.version}.`}>
              <RadioGroup
                value={base}
                onValueChange={setChoice}
                options={[
                  {
                    value: 'current',
                    label: `The present rules, version ${present.version}`,
                    description: missing.length > 0 ? `Not possible: ${missing.join(', ')} ${missing.length === 1 ? 'is not a parameter' : 'are not parameters'} of version ${present.version}.` : 'Only the values change. They were found with other rules: run a backtest before you rely on them.',
                    disabled: missing.length > 0,
                  },
                  { value: 'searched', label: `The rules that were searched, ${searched}`, description: `What was changed since is not in the new version. It stays in the history as version ${present.version}.` },
                ]}
              />
            </Field>
            {base === 'searched' ? (
              <Callout tone="warning" title="This undoes what was changed since the search">
                <ul aria-label="Changes that are undone" className="max-h-48 list-disc overflow-y-auto pl-4">
                  {changes.map(({ path, from, to }) => (
                    <li key={path} className="break-words">
                      <span className="font-mono text-xs">{pathLabel(path)}</span>{' '}
                      {from === undefined ? (
                        <>comes back: <span className="font-mono text-xs">{valueText(path, to)}</span></>
                      ) : to === undefined ? (
                        <>is left out: <span className="font-mono text-xs">{valueText(path, from)}</span></>
                      ) : (
                        <>
                          goes from <span className="font-mono text-xs">{valueText(path, from)}</span> back to <span className="font-mono text-xs">{valueText(path, to)}</span>
                        </>
                      )}
                    </li>
                  ))}
                </ul>
              </Callout>
            ) : null}
          </>
        ) : null}
        <Field label="Version note" labelAside="optional" hint="Shown in the version history.">
          <Input value={note} maxLength={300} placeholder={defaultNote} onChange={(event) => setNote(event.target.value)} />
        </Field>
        {apply.error ? <ErrorState compact error={apply.error} title="Could not apply the parameters" unsure={unsure} /> : null}
      </form>
    </Dialog>
  )
}
