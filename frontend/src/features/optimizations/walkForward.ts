/** Reading a walk-forward report: chart series and the verdict in words. Pure functions. */
import type { SeriesPoint } from '@/charts'
import { counted, formatDecimal, formatPercent } from '@/lib/format'

import { dayOf } from '../backtests/result'
import type { againstLuck } from '../backtests/TriesCard'
import type { WalkForwardFigures, WalkForwardReport, WalkForwardWindow } from './types'

/** Below this share of the training return the search probably fits noise (the server warns at the same value). */
export const LOW_EFFICIENCY = 0.5
/** With less evidence than this a favourable result is not presented as a success. */
const ENOUGH = { windows: 5, trades: 30 }

/**
 * The value a parameter had on every session of the curve: a line with steps on the time axis of the equity
 * chart. Test parts without parameters (the account waited in cash) contribute nothing.
 */
export function parameterSteps(sessions: readonly number[], windows: readonly WalkForwardWindow[], name: string): SeriesPoint[] {
  const out: SeriesPoint[] = []
  let position = 0
  for (const session of sessions) {
    const time = dayOf(session)
    while (position < windows.length - 1 && time > (windows[position] as WalkForwardWindow).test_end) position += 1
    const window = windows[position]
    const value = window?.params?.[name]
    // The first point of the curve is the close before the first test part.
    if (window && value !== undefined && time >= window.test_start) out.push({ time, value })
  }
  return out
}

export interface Verdict {
  tone: 'success' | 'info' | 'warning'
  title: string
  text: string
}

const perYear = (value: number) => `${formatPercent(value, { decimals: 1, sign: 'always' })} a year`

/**
 * What the analysis says, for someone who meets the term for the first time. It is good news only when the result
 * also beats what luck would give the best of all tries (`luck`), which the card "Skill or luck?" explains.
 */
export function verdictOf(figures: WalkForwardFigures, luck: ReturnType<typeof againstLuck>): Verdict {
  const { efficiency, in_sample_annual_return: trained, out_of_sample_annual_return: tested } = figures
  if (trained === null) {
    return { tone: 'warning', title: 'No parameter set could be chosen', text: 'No training part produced enough trades to rank a parameter set, so the account never traded.' }
  }
  if (trained <= 0) {
    return { tone: 'warning', title: 'The strategy did not work even in training', text: `The best parameters returned ${perYear(trained)} on the data they were chosen on. There is no gain that could carry over.` }
  }
  if (tested === null || efficiency === null) {
    return { tone: 'warning', title: 'Too few unseen sessions for a verdict', text: `On the data they were chosen on, the best parameters returned ${perYear(trained)}. The sessions that followed are too few to project a yearly return from them. Use a longer period.` }
  }
  const compared = `On the data they were chosen on, the best parameters returned ${perYear(trained)}. On the sessions that followed, which the search had not seen, the account returned ${perYear(tested)}.`
  if (tested <= 0) return { tone: 'warning', title: 'Nothing carried over to unseen data', text: `${compared} The search found patterns of the past that did not continue.` }
  if (efficiency < LOW_EFFICIENCY) return { tone: 'warning', title: 'Most of the return was lost on unseen data', text: `${compared} That is ${formatPercent(efficiency, { decimals: 0 })} of it; below half, the search probably fits noise.` }
  const thin = figures.windows < ENOUGH.windows || figures.trades < ENOUGH.trades
  return {
    tone: !thin && luck?.beats ? 'success' : 'info',
    title: 'A good part of the return carried over to unseen data',
    text: `${compared} That is ${formatPercent(efficiency, { decimals: 0 })} of it. ${thin ? `With ${counted(figures.windows, 'window')} and ${counted(figures.trades, 'closed trade')} this can still be luck.` : 'It is one path through the past, not a promise.'}${luck ? ` ${luck.text}` : ''}`,
  }
}

/** How far the choice of a parameter moved over the analysis. */
export function movementOf(parameter: WalkForwardReport['parameters'][number]): string {
  const chosen = parameter.values.filter((value) => value !== null)
  if (chosen.length < 2) return 'Chosen fewer than two times.'
  const between = `Searched from ${formatDecimal(parameter.low)} to ${formatDecimal(parameter.high)}.`
  if (parameter.changes === 0) return `${between} The same value every time.`
  return `${between} Changed ${parameter.changes} of ${chosen.length - 1} times.`
}
