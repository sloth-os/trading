/** Reading a walk-forward report: chart series and the verdict in words. Pure functions. */
import type { SeriesPoint } from '@/charts'
import { formatDecimal, formatPercent } from '@/lib/format'

import type { WalkForwardFigures, WalkForwardReport, WalkForwardWindow } from './types'

/** Below this share of the training return the search probably fits noise (the server warns at the same value). */
export const LOW_EFFICIENCY = 0.5

/**
 * The value a parameter had on each test part, as a line with steps: every part contributes its first and last
 * day. Parts without parameters (the account waited in cash) leave a gap in the data.
 */
export function parameterSteps(windows: readonly WalkForwardWindow[], name: string): SeriesPoint[] {
  return windows.flatMap((window) => {
    const value = window.params?.[name]
    if (value === undefined) return []
    return [
      { time: window.test_start, value },
      { time: window.test_end, value },
    ]
  })
}

export interface Verdict {
  tone: 'success' | 'warning'
  title: string
  text: string
}

const perYear = (value: number) => `${formatPercent(value, { decimals: 1, sign: 'always' })} a year`

/** What the analysis says, for someone who meets the term for the first time. */
export function verdictOf(figures: WalkForwardFigures): Verdict {
  const { efficiency, in_sample_annual_return: trained, out_of_sample_annual_return: tested } = figures
  if (tested === null || trained === null) {
    return { tone: 'warning', title: 'No parameter set could be chosen', text: 'No training part produced enough trades to rank a parameter set, so the account never traded.' }
  }
  if (efficiency === null) {
    return { tone: 'warning', title: 'The strategy did not work even in training', text: `The best parameters returned ${perYear(trained)} on the data they were chosen on. There is no gain that could carry over.` }
  }
  const compared = `On the data they were chosen on, the best parameters returned ${perYear(trained)}. On the sessions that followed, which the search had not seen, the account returned ${perYear(tested)}.`
  if (tested <= 0) return { tone: 'warning', title: 'Nothing carried over to unseen data', text: `${compared} The search found patterns of the past that did not continue.` }
  if (efficiency < LOW_EFFICIENCY) return { tone: 'warning', title: 'Most of the return was lost on unseen data', text: `${compared} That is ${formatPercent(efficiency, { decimals: 0 })} of it; below half, the search probably fits noise.` }
  return {
    tone: 'success',
    title: 'A good part of the return carried over to unseen data',
    text: `${compared} That is ${formatPercent(efficiency, { decimals: 0 })} of it. It is one path through the past, not a promise.`,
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
