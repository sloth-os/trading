import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { AiBuilder } from './AiBuilder'
import { STARTER_SPEC } from './spec'
import type { Issue } from './types'

afterEach(() => vi.unstubAllGlobals())

function streamDraft(demo: boolean, issues: Issue[] = []) {
  const events: [string, unknown][] = [
    ['message.start', { message_id: null, provider: { id: 1, name: 'Provider', protocol: 'openai', demo }, model: 'm' }],
    ['draft', { spec: { ...STARTER_SPEC, name: 'Generated' }, issues, valid: true }],
    ['message.end', { stop_reason: 'end_turn' }],
  ]
  const body = events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }))))
}

describe('AiBuilder', () => {
  it.each([
    { demo: true, labels: ['AI-generated', 'Demo output'] },
    { demo: false, labels: ['AI-generated'] },
  ])('labels the draft of a model (demo: $demo)', async ({ demo, labels }) => {
    streamDraft(demo)
    renderWithProviders(<AiBuilder route={{ promptField: 'prompt', specField: null }} currentSpec={STARTER_SPEC} onAccept={vi.fn()} />)
    const user = userEvent.setup()
    await user.type(screen.getByRole('textbox', { name: 'Idea' }), 'Buy the trend')
    await user.click(screen.getByRole('button', { name: 'Generate draft' }))
    const draft = within(await screen.findByRole('region', { name: 'Draft' }))
    expect(['AI-generated', 'Demo output'].filter((label) => draft.queryByText(label))).toEqual(labels)
  })

  it('names the part of the strategy an issue is about, and nothing when it is about the whole', async () => {
    streamDraft(false, [
      { path: '$', level: 'warning', message: 'The strategy has no exit.' },
      { path: '$.signals.long_entry', level: 'warning', message: 'The rule is never true.' },
    ])
    renderWithProviders(<AiBuilder route={{ promptField: 'prompt', specField: null }} currentSpec={STARTER_SPEC} onAccept={vi.fn()} />)
    const user = userEvent.setup()
    await user.type(screen.getByRole('textbox', { name: 'Idea' }), 'Buy')
    await user.click(screen.getByRole('button', { name: 'Generate draft' }))
    const issues = within(await screen.findByRole('region', { name: 'Issues' })).getAllByRole('listitem')
    expect(issues.map((item) => item.textContent)).toEqual(['Warning The strategy has no exit.', 'Warning signals \u203A long_entry The rule is never true.'])
  })
})
