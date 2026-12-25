import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockReply } from '../trade/testing'
import { AiBuilder } from './AiBuilder'
import { STARTER_SPEC } from './spec'
import type { Issue } from './types'

afterEach(() => vi.unstubAllGlobals())

const DEMO = { id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }
const WORK = { id: 3, name: 'Work endpoint', demo: false, system: false, enabled: true, is_default: true, default_model: 'large', models: [] }

interface Answers {
  demo?: boolean
  issues?: Issue[]
  /** The answer to the list of model providers. */
  providers?: () => MockReply
  /** What the builder answers in the place of a draft. */
  refusal?: MockReply
  /** The model says no word: the answer ends when the request is given up. */
  silent?: boolean
}

/** The builder on a server that answers every idea with the same draft. Returns the requests for a draft. */
function open({ demo = false, issues = [], providers = () => ({ body: [DEMO, WORK] }), refusal, silent = false }: Answers = {}) {
  const calls = mockApi((call) => (call.path === '/llm/providers' ? providers() : call.path === '/ai/strategy' ? (refusal ?? { body: null }) : undefined))
  const events: [string, unknown][] = [
    ['message.start', { message_id: null, provider: { id: 1, name: 'Provider', protocol: 'openai', demo }, model: 'm' }],
    ['status', { stage: 'calling_model' }],
    ...(silent
      ? []
      : ([
          ['draft', { spec: { ...STARTER_SPEC, name: 'Generated' }, issues, valid: true }],
          ['message.end', { stop_reason: 'end_turn' }],
        ] as [string, unknown][])),
  ]
  const stream = events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')
  const answer = fetch
  vi.stubGlobal('fetch', async (input: Request | string | URL, init?: RequestInit) => {
    const response = await answer(input, init)
    if (!response.ok || !String(input instanceof Request ? input.url : input).endsWith('/ai/strategy')) return response
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(stream))
        if (silent) init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')))
        else controller.close()
      },
    })
    return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } })
  })
  renderRoutes([{ path: '/', element: <AiBuilder route={{ promptField: 'prompt', specField: null }} currentSpec={STARTER_SPEC} onAccept={vi.fn()} /> }])
  return { requests: () => calls.filter((call) => call.path === '/ai/strategy').map((call) => call.body) }
}

const generate = () => screen.getByRole('button', { name: 'Generate draft' })
const whoAnswers = () => screen.getByText(/turns the description into a strategy document/)

async function ask(idea: string) {
  await userEvent.type(screen.getByRole('textbox', { name: 'Idea' }), idea)
  await waitFor(() => expect(generate()).toBeEnabled())
  await userEvent.click(generate())
}

describe('AiBuilder', () => {
  it.each([
    { demo: true, labels: ['AI-generated', 'Demo output'] },
    { demo: false, labels: ['AI-generated'] },
  ])('labels the draft of a model (demo: $demo)', async ({ demo, labels }) => {
    open({ demo })
    await ask('Buy the trend')
    const draft = within(await screen.findByRole('region', { name: 'Draft' }))
    expect(['AI-generated', 'Demo output'].filter((label) => draft.queryByText(label))).toEqual(labels)
  })

  it('says that it was stopped, and the keyboard goes on from there', async () => {
    open({ silent: true })
    await ask('Buy the trend')
    const progress = within(await screen.findByRole('region', { name: 'Builder progress' }))
    expect(await progress.findByText('Asking the model')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    expect(await progress.findByText('The request was stopped. Change the description and try again.')).toBeInTheDocument()
    expect(progress.queryByText('✓')).not.toBeInTheDocument()
    await waitFor(() => expect(document.body).not.toHaveFocus())
    expect(document.activeElement).toContainElement(generate())
  })

  it('forgets a discarded draft with everything that was said about it', async () => {
    open()
    await ask('Buy the trend')
    await screen.findByRole('region', { name: 'Draft' })
    await userEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(screen.queryByRole('region', { name: 'Draft' })).not.toBeInTheDocument()
    expect(screen.queryByText('No draft was produced')).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Builder progress' })).not.toBeInTheDocument()
  })

  it('names the part of the strategy an issue is about, and nothing when it is about the whole', async () => {
    open({
      issues: [
        { path: '$', level: 'warning', message: 'The strategy has no exit.' },
        { path: '$.signals.long_entry', level: 'warning', message: 'The rule is never true.' },
      ],
    })
    await ask('Buy')
    const issues = within(await screen.findByRole('region', { name: 'Issues' })).getAllByRole('listitem')
    expect(issues.map((item) => item.textContent)).toEqual(['Warning The strategy has no exit.', 'Warning signals \u203A long_entry The rule is never true.'])
  })

  it('names the provider that gets the idea before it is sent, and asks no other one', async () => {
    const { requests } = open()
    await waitFor(() => expect(whoAnswers()).toHaveTextContent(/^Work endpoint turns/))
    await ask('Buy the trend')
    await screen.findByRole('region', { name: 'Draft' })
    expect(requests()).toEqual([{ prompt: 'Buy the trend', provider_id: 3 }])
  })

  it('names the next provider when the one it named was disabled in the meantime', async () => {
    let providers = [DEMO, WORK]
    const { requests } = open({ providers: () => ({ body: providers }), refusal: apiError(404, 'provider_not_found', 'This provider does not exist or is disabled.') })
    await waitFor(() => expect(whoAnswers()).toHaveTextContent(/^Work endpoint turns/))
    providers = [DEMO, { ...WORK, enabled: false }]
    await ask('Buy the trend')
    expect(await screen.findByText('This provider does not exist or is disabled.')).toBeInTheDocument()
    await waitFor(() => expect(whoAnswers()).toHaveTextContent(/^Demo model \(not an LLM\) turns/))
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(requests()).toEqual([3, 1].map((provider_id) => ({ prompt: 'Buy the trend', provider_id }))))
  })

  it('sends nothing when nobody answers by default, and leads to the model providers', async () => {
    const { requests } = open({ providers: () => ({ body: [{ ...WORK, is_default: false }] }) })
    expect(await screen.findByRole('link', { name: 'Settings → Model providers' })).toHaveAttribute('href', '/settings/providers')
    await userEvent.type(screen.getByRole('textbox', { name: 'Idea' }), 'Buy the trend{Control>}{Enter}{/Control}')
    expect(generate()).toBeDisabled()
    expect(requests()).toEqual([])
  })

  it('sends nothing before it is known who answers', async () => {
    let reachable = false
    const { requests } = open({ providers: () => (reachable ? { body: [WORK] } : apiError(503, 'unavailable', 'The server is restarting.')) })
    expect(await screen.findByText('The model providers could not be loaded')).toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: 'Idea' }), 'Buy the trend')
    expect(generate()).toBeDisabled()
    reachable = true
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(generate()).toBeEnabled())
    expect(whoAnswers()).toHaveTextContent(/^Work endpoint turns/)
    expect(requests()).toEqual([])
  })
})
