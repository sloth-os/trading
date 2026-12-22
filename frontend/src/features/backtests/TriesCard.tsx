/** Skill or luck: how often a strategy was tried, and what the best of so many worthless ones would show by chance. */
import type { components } from '@/lib/api/schema'
import { formatNumber, MISSING_RATIO_REASON } from '@/lib/format'
import { Card, KeyValueList, NotGiven } from '@/ui'

export type Tries = components['schemas']['TriesOut']
type Luck = components['schemas']['LuckOut']

export type ReportKind = 'backtest' | 'search' | 'walk_forward'

/** Below this many parameter sets the distance between their results is a poor measure (rule for all figures). */
const FEW_SETS = 20

const count = (value: number) => formatNumber(value, { decimals: 0 })
const ratio = (value: number) => formatNumber(value, { decimals: 2 })
const times = (value: number) => (value === 1 ? 'once' : `${count(value)} times`)

const REPORT: Record<ReportKind, string> = { backtest: 'this backtest', search: 'this search', walk_forward: 'this analysis' }

/** The comparison in one or two sentences, for someone who has never heard of a Sharpe ratio by luck. */
export function luckSentence(tries: number, luck: Luck | null): string {
  if (tries === 1) return 'This was the first try, so nothing was picked out of many yet. Every further backtest and every parameter set of a search is another chance to be lucky, and is counted here.'
  if (!luck) return `Whoever tries often enough finds a rule that did well by chance. This result has no Sharpe ratio to compare with that.`
  const period = luck.days === null ? 'the same period' : `the same ${count(luck.days)} days`
  const alike = luck.spread === 'search' ? ', as far apart as the parameter sets of this search,' : ''
  const setting = `If ${count(tries)} strategies without any merit${alike} were tried over ${period}, the best of them would show a Sharpe ratio of about ${ratio(luck.lucky_sharpe)} by luck alone.`
  return luck.sharpe > luck.lucky_sharpe ? `${setting} This result, ${ratio(luck.sharpe)}, is better than that. It can still be luck: the yardstick is what to expect, not the most that can happen.` : `${setting} This result, ${ratio(luck.sharpe)}, is no better, so it is no evidence of skill.`
}

/** Whether a result beats the yardstick of luck, with the sentence for a verdict elsewhere on the page; null: nothing to compare. */
export function againstLuck(tries: Tries | null | undefined): { beats: boolean; text: string } | null {
  const luck = tries?.luck
  if (!tries || !luck || tries.total === 1) return null
  const beats = luck.sharpe > luck.lucky_sharpe
  const yardstick = `the ${ratio(luck.lucky_sharpe)} that luck alone would give the best of ${count(tries.total)} tries`
  return { beats, text: beats ? `The Sharpe ratio of this result, ${ratio(luck.sharpe)}, is also better than ${yardstick}.` : `But the Sharpe ratio of this result, ${ratio(luck.sharpe)}, is no better than ${yardstick}, so it is no evidence of skill.` }
}

function Assumptions({ tries, kind }: { tries: Tries; kind: ReportKind }) {
  const luck = tries.luck
  return (
    <details className="mt-3 text-sm">
      <summary className="cursor-pointer text-xs font-medium text-muted">What is counted, and what is assumed</summary>
      <ul className="mt-2 list-disc space-y-1 pl-5 text-xs leading-5 text-muted">
        <li>Counted are the stored backtests of all versions of the strategy and every parameter set of its searches, in a walk-forward analysis once per window. Deleting a report does not lower the number. Backtests that a model runs in a conversation are not stored and cannot be counted.</li>
        {luck ? <li>The yardstick assumes independent tries. Similar ones, such as neighbouring values of a parameter, count for less: the best of them would reach less by luck.</li> : null}
        {luck?.spread === 'search' ? <li>How far worthless tries lie apart is measured among the parameter sets of this search.{tries.own < FEW_SETS ? ` With only ${count(tries.own)} of them, that distance is uncertain: if they are much alike, the yardstick is too low.` : ''}</li> : null}
        {luck?.spread === 'sampling' ? <li>{kind === 'search' ? 'The results of this search are too few or all the same, which does not show' : 'One result cannot show'} how far tries lie apart. Used instead is the spread that chance alone gives the Sharpe ratio of a worthless strategy over that many days.</li> : null}
        {luck && kind === 'walk_forward' ? <li>The unseen test parts were not used to choose anything within this analysis. Counting its own parameter sets against them makes the yardstick a strict one.</li> : null}
      </ul>
    </details>
  )
}

export function TriesCard({ tries, kind }: { tries: Tries | null | undefined; kind: ReportKind }) {
  if (!tries) return null
  const luck = tries.luck
  const before = tries.earlier === null ? 'earlier tries are unknown, because it belongs to no saved strategy' : tries.earlier === 0 ? 'none before' : `${count(tries.earlier)} before`
  return (
    <Card title="Skill or luck?" description={`This strategy has been tried ${times(tries.total)} up to this report.`}>
      <KeyValueList
        layout="grid"
        items={[
          { label: 'Tries so far', value: count(tries.total), hint: `${count(tries.own)} in ${REPORT[kind]}, ${before}` },
          { label: 'Sharpe ratio of this result', value: luck ? ratio(luck.sharpe) : <NotGiven reason={MISSING_RATIO_REASON} />, hint: kind === 'search' ? 'Best parameters, in sample' : kind === 'walk_forward' ? 'On unseen data' : undefined },
          { label: 'Best of as many worthless tries', value: tries.total === 1 ? 'Nothing to compare yet' : luck ? ratio(luck.lucky_sharpe) : <NotGiven reason={MISSING_RATIO_REASON} />, hint: 'Sharpe ratio expected by luck' },
        ]}
      />
      <p className="mt-3 max-w-prose text-sm text-fg">{luckSentence(tries.total, luck)}</p>
      {tries.origin ? <p className="mt-2 max-w-prose text-sm text-muted">{tries.origin} The tries of the original are not counted here.</p> : null}
      <Assumptions tries={tries} kind={kind} />
    </Card>
  )
}
