import { describe, expect, it } from 'vitest'

import { answeringProvider } from './answering'
import cases from './answering.cases.json'

interface Row {
  id: number
  kind: string
  enabled?: boolean
  default?: boolean
}

describe('the provider that answers', () => {
  // The server is tested with the same table (`tests/unit/ai/test_ai_providers.py`).
  it.each(cases)('$case', ({ providers, chosen, answers }) => {
    const list = (providers as Row[]).map((row) => ({ id: row.id, enabled: row.enabled ?? true, is_default: row.default ?? false, system: row.kind !== 'own', demo: row.kind === 'demo' }))
    // The order of the list does not matter.
    for (const order of [list, list.toReversed()]) {
      const answer = answeringProvider(order, { providerId: chosen, model: '' })
      expect(answer.provider?.id ?? null).toBe(answers)
      expect(answer.missed).toBe(chosen !== null && chosen !== answers)
    }
  })

  it('a deleted provider leaves its model behind: the choice is missed, whoever answers now', () => {
    const own = { id: 3, enabled: true, is_default: true, system: false, demo: false }
    expect(answeringProvider([own], { providerId: null, model: 'model-of-the-deleted-one' })).toEqual({ provider: own, missed: true, chosen: null })
    expect(answeringProvider([own], { providerId: null, model: '' }).missed).toBe(false)
  })
})
