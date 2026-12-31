import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent, { type UserEvent } from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { createTestQueryClient, renderRoutes } from '@/test/render'

import { apiError, mockApi } from '../trade/testing'
import { strategyKeys } from './api'
import { STARTER_SPEC } from './spec'
import { StrategyEditor, StrategyEditorPage } from './StrategyEditorPage'

afterEach(() => vi.unstubAllGlobals())

const reference = { language: { functions: [{ name: 'sma', signature: 'sma(series, n)', description: 'Simple moving average.', category: 'Trend' }], series: ['close'], operators: [] }, spec_schema: {}, limits: {} }

function mockEditorApi(issuesFor: (spec: Record<string, unknown>) => unknown[] = () => []) {
  return mockApi((call) => {
    if (call.path === '/quant/reference') return { body: reference }
    if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
    if (call.path === '/quant/validate') return { body: { valid: true, issues: issuesFor((call.body as { spec: Record<string, unknown> }).spec), normalized: null } }
    return undefined
  })
}

const renderEditor = () => renderRoutes([{ path: '/', element: <StrategyEditor strategy={null} initialSpec={{ ...STARTER_SPEC, universe: ['AAPL'] }} /> }])

// One input event for the whole text. Typed key by key, the form is computed again for each character: that was half of
// the time of these tests and brought them near the time limit of a test on a busy machine.
async function append(user: UserEvent, field: HTMLElement, text: string) {
  await user.click(field)
  await user.paste(text)
}

async function replaceText(user: UserEvent, field: HTMLElement, text: string) {
  await user.clear(field)
  await user.paste(text)
}

describe('StrategyEditor', () => {
  it('keeps the form and the JSON text in step, in both directions', async () => {
    mockEditorApi()
    renderEditor()
    const user = userEvent.setup()
    const name = await screen.findByRole('textbox', { name: 'Name' })
    await replaceText(user, name, 'Trend follower')
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Trend follower')

    await user.click(screen.getByRole('tab', { name: 'JSON' }))
    const text = await screen.findByRole('textbox', { name: 'Strategy JSON' })
    const document = JSON.parse((text as HTMLTextAreaElement).value) as Record<string, unknown>
    expect(document.name).toBe('Trend follower')

    fireEvent.change(text, { target: { value: JSON.stringify({ ...document, name: 'Edited as text', universe: ['AAPL', 'MSFT'] }, null, 2) } })
    await user.click(screen.getByRole('tab', { name: 'Form' }))
    expect(await screen.findByRole('textbox', { name: 'Name' })).toHaveValue('Edited as text')
    expect(within(screen.getByRole('list', { name: 'Universe symbols' })).getByText('MSFT')).toBeInTheDocument()
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
  })

  it.each([
    [404, false],
    [503, true],
  ])('goes on asking after a strategy that could not be read with %i: %s', async (status, again) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const calls = mockApi((call) => (call.path === '/strategies/4' ? apiError(status, 'refused', 'No answer.') : undefined))
      const asked = () => calls.filter((call) => call.path === '/strategies/4').length
      renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4' })
      await waitFor(() => expect(asked()).toBe(1))
      await act(() => vi.advanceTimersByTimeAsync(45_000))
      expect(asked()).toBe(again ? 3 : 1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('leads back to the strategies when the strategy is gone', async () => {
    mockApi((call) => (call.path === '/strategies/4' ? apiError(404, 'strategy_not_found', 'This strategy does not exist.') : undefined))
    renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4' })
    expect(await screen.findByRole('link', { name: 'Back to the strategies' })).toHaveAttribute('href', '/strategies')
    expect(screen.getByText('This strategy does not exist')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument()
  })

  it('keeps unsaved edits when the strategy cannot be read again in the background', async () => {
    let reachable = true
    mockApi((call) => {
      if (call.path === '/quant/reference') return { body: reference }
      if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
      if (call.path === '/quant/validate') return { body: { valid: true, issues: [], normalized: null } }
      if (call.path === '/strategies/4') return reachable ? { body: { id: 4, name: 'Trend', version: 1, tags: [], spec: { ...STARTER_SPEC, universe: ['AAPL'] } } } : apiError(503, 'unavailable', 'The server is restarting.')
      return undefined
    })
    const queryClient = createTestQueryClient()
    renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4', queryClient })
    const user = userEvent.setup()
    await append(user, await screen.findByRole('textbox', { name: 'Name' }), ' two')
    reachable = false
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: strategyKeys.detail(4), exact: true })
      // Observers are told in a task of their own.
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(queryClient.getQueryState(strategyKeys.detail(4))?.status).toBe('error')
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue(`${STARTER_SPEC.name} two`)
  })

  describe('when the strategy is deleted while it is open', () => {
    const SAVED = { ...STARTER_SPEC, universe: ['AAPL'] }
    const saved = (id: number, spec: unknown = SAVED) => ({ id, name: 'Trend', version: 1, tags: [], spec })
    /** The strategy is open. `gone` deletes it elsewhere, and the page finds out unless it has `heard` nothing; `lost`: its own deletion is carried out without an answer. */
    async function openStrategy({ lost = false } = {}) {
      let there = true
      let created: unknown = null
      const calls = mockApi((call) => {
        if (call.path === '/quant/reference') return { body: reference }
        if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
        if (call.path === '/quant/validate') return { body: { valid: true, issues: [], normalized: null } }
        if (call.path === '/strategies' && call.method === 'POST') {
          created = (call.body as { spec: unknown }).spec
          return { status: 201, body: saved(5, created) }
        }
        if (call.path === '/strategies/5') return { body: saved(5, created) }
        if (call.path === '/strategies/4' && call.method === 'DELETE') {
          there = false
          if (lost) return Promise.reject(new TypeError('Failed to fetch'))
        }
        if (call.path === '/strategies/4') return there ? { body: saved(4) } : apiError(404, 'strategy_not_found', 'This strategy does not exist.')
        return undefined
      })
      const queryClient = createTestQueryClient()
      renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4', queryClient })
      const name = await screen.findByRole('textbox', { name: 'Name' })
      const gone = async ({ heard = true } = {}) => {
        there = false
        if (!heard) return
        await act(async () => {
          await queryClient.refetchQueries({ queryKey: strategyKeys.detail(4), exact: true })
          await new Promise((resolve) => setTimeout(resolve, 0))
        })
      }
      return { user: userEvent.setup(), calls, name, gone }
    }

    it('says so, elsewhere or here without an answer', async () => {
      const elsewhere = await openStrategy()
      await elsewhere.gone()
      expect(await screen.findByText('This strategy does not exist')).toBeInTheDocument()
      cleanup()

      const { user } = await openStrategy({ lost: true })
      await user.click(screen.getByRole('button', { name: 'More actions' }))
      await user.click(await screen.findByRole('menuitem', { name: 'Delete strategy' }))
      await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete strategy' }))
      expect(await screen.findByText('No answer from the server')).toBeInTheDocument()
      expect(screen.getByText('This strategy does not exist')).toBeInTheDocument()
      expect(screen.queryByText(/Could not refresh/)).not.toBeInTheDocument()
    })

    it('keeps unsaved edits, and saving them creates a new strategy', async () => {
      const { user, calls, name, gone } = await openStrategy()
      await append(user, name, ' two')
      await gone()
      expect(screen.getByText('This strategy was deleted')).toBeInTheDocument()
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue(`${STARTER_SPEC.name} two`)
      expect(screen.queryByText(/Could not refresh/)).not.toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Save strategy' }))
      expect(await screen.findByText('Strategy saved')).toBeInTheDocument()
      expect(screen.queryByText('This strategy does not exist')).not.toBeInTheDocument()
      await waitFor(() => expect(screen.getByText('Version 1')).toBeInTheDocument())
      expect(screen.queryByText('This strategy was deleted')).not.toBeInTheDocument()
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue(`${STARTER_SPEC.name} two`)
      expect(calls.filter((call) => call.method === 'POST' && call.path === '/strategies').map((call) => call.body)).toMatchObject([{ spec: { name: `${STARTER_SPEC.name} two` } }])
      expect(calls.filter((call) => call.method === 'PATCH')).toEqual([])
    })

    it('finds out when a version is refused, and forgets the failure with the new strategy', async () => {
      const { user, name, gone } = await openStrategy()
      await append(user, name, ' two')
      await gone({ heard: false })
      await user.click(screen.getByRole('button', { name: 'Save new version' }))
      await user.click(within(await screen.findByRole('dialog', { name: 'Save a new version' })).getByRole('button', { name: 'Save version' }))
      expect(await screen.findByText('This strategy was deleted')).toBeInTheDocument()
      expect(screen.getByText('Could not save the strategy')).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Save strategy' }))
      expect(await screen.findByText('Strategy saved')).toBeInTheDocument()
      await waitFor(() => expect(screen.getByText('Version 1')).toBeInTheDocument())
      expect(screen.queryByText('Could not save the strategy')).not.toBeInTheDocument()
    })

    it('says in the open dialog that a new strategy is created, and closes it then', async () => {
      const { user, name, gone } = await openStrategy()
      await append(user, name, ' two')
      await user.click(screen.getByRole('button', { name: 'Save new version' }))
      await screen.findByRole('dialog', { name: 'Save a new version' })
      await gone()
      const dialog = await screen.findByRole('dialog', { name: 'Save as a new strategy' })
      expect(dialog).toHaveTextContent('The strategy was deleted in the meantime.')
      await user.click(within(dialog).getByRole('button', { name: 'Save strategy' }))
      expect(await screen.findByText('Strategy saved')).toBeInTheDocument()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
  })

  describe('when a newer version is saved elsewhere', () => {
    const spec = (name: string) => ({ ...STARTER_SPEC, name, universe: ['AAPL'] })
    async function openAndSaveElsewhere(edit: string) {
      let stored = { id: 4, name: 'Trend', version: 1, tags: [], spec: spec('One') }
      const calls = mockApi((call) => {
        if (call.path === '/quant/reference') return { body: reference }
        if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
        if (call.path === '/quant/validate') return { body: { valid: true, issues: [], normalized: null } }
        if (call.path === '/strategies/4' && call.method === 'PATCH') stored = { ...stored, version: stored.version + 1, spec: (call.body as { spec: ReturnType<typeof spec> }).spec }
        if (call.path === '/strategies/4') return { body: stored }
        return undefined
      })
      const queryClient = createTestQueryClient()
      renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4', queryClient })
      const user = userEvent.setup()
      const name = await screen.findByRole('textbox', { name: 'Name' })
      if (edit) await append(user, name, edit)
      stored = { ...stored, version: 2, spec: spec('Two') }
      await act(() => queryClient.refetchQueries({ queryKey: strategyKeys.detail(4), exact: true }))
      expect(await screen.findByText('Version 2 was saved elsewhere')).toBeInTheDocument()
      return { user, calls, name }
    }

    it('asks before the edits that were set aside are left behind', async () => {
      const { user } = await openAndSaveElsewhere(' edited')
      await user.click(screen.getByRole('button', { name: 'Load version 2' }))
      await user.click(screen.getByRole('link', { name: 'Strategies' }))
      const question = await screen.findByRole('alertdialog', { name: 'Discard the unsaved changes?' })
      await user.click(within(question).getByRole('button', { name: 'Keep editing' }))
      await user.click(await screen.findByRole('button', { name: 'Take my edits back' }))
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('One edited')
    })

    it('keeps the edits, loads the version on request and gives the edits back', async () => {
      const { user, name } = await openAndSaveElsewhere(' edited')
      expect(name).toHaveValue('One edited')

      await user.click(screen.getByRole('button', { name: 'Load version 2' }))
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Two')
      expect(screen.queryByText('Version 2 was saved elsewhere')).not.toBeInTheDocument()
      expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()

      await user.click(screen.getByRole('button', { name: 'Take my edits back' }))
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('One edited')
      expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
      expect(screen.queryByText('Your unsaved edits are set aside')).not.toBeInTheDocument()
    })

    it('lets the user go on and save a version after it', async () => {
      const { user, calls } = await openAndSaveElsewhere(' edited')
      await user.click(screen.getByRole('button', { name: 'Go on with version 1' }))
      expect(screen.queryByText('Version 2 was saved elsewhere')).not.toBeInTheDocument()
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('One edited')
      await user.click(screen.getByRole('button', { name: 'Save new version' }))
      await user.click(await screen.findByRole('button', { name: 'Save version' }))
      expect(await screen.findByText('Saved as version 3')).toBeInTheDocument()
      expect(calls.find((call) => call.method === 'PATCH')?.body).toMatchObject({ spec: { name: 'One edited' } })
      expect(screen.queryByText(/was saved elsewhere/)).not.toBeInTheDocument()
    })
  })

  it.each([
    { what: 'was saved', saved: true, own: false },
    { what: 'was saved in the form of the server', saved: true, own: true },
    { what: 'was not saved', saved: false, own: true },
  ])('knows its own version when the answer to saving it is lost and it $what', async ({ saved, own }) => {
    let stored = { id: 4, name: 'Trend', version: 1, tags: [], spec: { ...STARTER_SPEC, universe: ['AAPL'] } }
    /** Without what is empty, with every default, and its parts in another order. */
    const normal = ({ signals: _none, risk, ...spec }: typeof stored.spec) => ({ risk: { ...risk, atr_period: 14 }, signals: {}, ...spec })
    mockApi((call) => {
      if (call.path === '/quant/reference') return { body: reference }
      if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
      const sent = (call.body as { spec: typeof stored.spec } | undefined)?.spec
      if (call.path === '/quant/validate' && sent) return { body: { valid: true, issues: [], normalized: own ? normal(sent) : sent } }
      if (call.path === '/strategies/4' && call.method === 'PATCH' && sent) {
        if (saved) stored = { ...stored, version: 2, spec: own ? normal(sent) : sent }
        return Promise.reject(new TypeError('Failed to fetch'))
      }
      if (call.path === '/strategies/4') return { body: stored }
      return undefined
    })
    renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4' })
    const user = userEvent.setup()
    await append(user, await screen.findByRole('textbox', { name: 'Name' }), ' two')
    await user.click(screen.getByRole('button', { name: 'Save new version' }))
    await user.click(await screen.findByRole('button', { name: 'Save version' }))
    expect(await screen.findByText(saved ? 'Saved as version 2' : 'No answer from the server', {}, { timeout: 3_000 })).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByText('Unsaved changes') === null).toBe(saved)
    expect(screen.queryByText('No answer from the server') === null).toBe(saved)
    expect(screen.queryByText(/was saved elsewhere/)).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue(`${STARTER_SPEC.name} two`)
  })

  describe('puts nothing in the place of unsaved edits without a way back', () => {
    const spec = (name: string) => ({ ...STARTER_SPEC, name, universe: ['AAPL'] })
    /** A strategy whose second version is called "Two", an AI builder that always answers with the same draft. */
    async function openEditor(path = '/strategies/4') {
      const builder = { '/api/v1/ai/strategy': { post: { requestBody: { content: { 'application/json': { schema: { properties: { prompt: {} } } } } } } } }
      const versions = [2, 1].map((version) => ({ version, note: '', source: 'user', created_at: '2026-01-02T10:00:00Z', spec: spec(version === 2 ? 'Two' : 'One') }))
      const strategy = { id: 4, name: 'Trend', description: '', version: 2, tags: [], visibility: 'private', archived: false, tries: 0, spec: spec('Two') }
      const calls = mockApi((call) => {
        if (call.path === '/quant/reference') return { body: reference }
        if (call.path.endsWith('/openapi.json')) return { body: { paths: builder } }
        if (call.path === '/llm/providers') return { body: [{ id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }] }
        if (call.path === '/quant/validate') return { body: { valid: true, issues: [], normalized: null } }
        if (call.path === '/strategies/4/versions') return { body: { items: versions, next_cursor: null } }
        if (call.path === '/strategies' && call.method === 'POST') return { status: 201, body: { ...strategy, version: 1, spec: (call.body as { spec: object }).spec } }
        if (call.path === '/strategies/4' && call.method === 'PATCH') return { body: { ...strategy, version: 3, spec: (call.body as { spec: object }).spec } }
        if (call.path === '/strategies/4') return { body: strategy }
        return undefined
      })
      const answer = fetch
      const stream = [
        ['draft', { spec: spec('Drafted'), issues: [] }],
        ['message.end', { stop_reason: 'end_turn' }],
      ].map(([event, data]) => `event: ${event as string}\ndata: ${JSON.stringify(data)}\n\n`)
      vi.stubGlobal('fetch', (input: Request | string | URL, init?: RequestInit) =>
        String(input instanceof Request ? input.url : input).endsWith('/ai/strategy') ? Promise.resolve(new Response(stream.join(''), { headers: { 'Content-Type': 'text/event-stream' } })) : answer(input, init),
      )
      const queryClient = createTestQueryClient()
      const { router } = renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path, queryClient })
      const user = userEvent.setup()
      await screen.findByRole('tab', { name: 'AI builder' })
      return { user, calls, strategy, queryClient, router }
    }
    const nameField = () => screen.getByRole('textbox', { name: 'Name' })
    async function choose(user: UserEvent, item: string) {
      await user.click(screen.getByRole('button', { name: 'More actions' }))
      await user.click(await screen.findByRole('menuitem', { name: item }))
    }
    async function loadFirstVersion(user: UserEvent) {
      await choose(user, 'Version history')
      await user.click(await screen.findByRole('button', { name: 'Load version 1 into the editor' }))
      await waitFor(() => expect(nameField()).toHaveValue('One'))
    }
    async function generateDraft(user: UserEvent) {
      await user.click(screen.getByRole('tab', { name: 'AI builder' }))
      const idea = screen.getByRole('textbox', { name: 'Idea' })
      if ((idea as HTMLTextAreaElement).value === '') await append(user, idea, 'Buy the trend')
      const generate = screen.getByRole('button', { name: 'Generate draft' })
      await waitFor(() => expect(generate).toBeEnabled())
      await user.click(generate)
      return screen.findByRole('button', { name: 'Accept into editor' })
    }
    async function acceptDraft(user: UserEvent) {
      await user.click(await generateDraft(user))
      expect(nameField()).toHaveValue('Drafted')
    }

    it('when a version of the history is loaded', async () => {
      const { user, calls } = await openEditor()
      await append(user, nameField(), ' edited')
      await loadFirstVersion(user)
      expect(screen.getByText(/They were made on version 2, before version 1 was loaded/)).toBeInTheDocument()

      await user.click(screen.getByRole('button', { name: 'Take my edits back' }))
      expect(nameField()).toHaveValue('Two edited')
      expect(screen.queryByText('Your unsaved edits are set aside')).not.toBeInTheDocument()
      // The note about the loaded version does not stay with other edits.
      await user.click(screen.getByRole('button', { name: 'Save new version' }))
      await user.click(await screen.findByRole('button', { name: 'Save version' }))
      await screen.findByText('Saved as version 3')
      expect(calls.find((call) => call.method === 'PATCH')?.body).toMatchObject({ spec: { name: 'Two edited' }, note: '', source: 'user' })
    })

    it('when an AI draft is accepted, and the history says that the draft came from the builder', async () => {
      const { user, calls } = await openEditor()
      await append(user, nameField(), ' edited')
      await acceptDraft(user)
      expect(screen.getByText(/before the AI draft was loaded/)).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Save new version' }))
      await user.click(await screen.findByRole('button', { name: 'Save version' }))
      await screen.findByText('Saved as version 3')
      expect(calls.find((call) => call.method === 'PATCH')?.body).toMatchObject({ spec: { name: 'Drafted' }, note: 'AI builder draft', source: 'ai' })

      await user.click(screen.getByRole('button', { name: 'Take my edits back' }))
      expect(nameField()).toHaveValue('Two edited')
    })

    it('when a link names an earlier version, which is loaded on request', async () => {
      const { user, router } = await openEditor('/strategies/4?version=1&view=form')
      expect(screen.getByText('The link leads to version 1')).toBeInTheDocument()
      expect(nameField()).toHaveValue('Two')
      await append(user, nameField(), ' edited')
      await user.click(await screen.findByRole('button', { name: 'Load version 1' }))
      expect(nameField()).toHaveValue('One')
      expect(screen.queryByText('The link leads to version 1')).not.toBeInTheDocument()
      expect(router.state.location.search).toBe('?view=form')

      await user.click(screen.getByRole('button', { name: 'Take my edits back' }))
      expect(nameField()).toHaveValue('Two edited')
    })

    it('one after the other: everything that was set aside can be taken back', async () => {
      const { user } = await openEditor()
      await append(user, nameField(), ' edited')
      await acceptDraft(user)
      await append(user, nameField(), ' again')
      await loadFirstVersion(user)
      const setAside = () => screen.getAllByText('Your unsaved edits are set aside')
      expect(setAside()).toHaveLength(2)

      await user.click(screen.getAllByRole('button', { name: 'Take my edits back' })[0] as HTMLElement)
      expect(nameField()).toHaveValue('Two edited')
      expect(setAside()).toHaveLength(1)
      // The edits in the editor make way for the others and stay at hand themselves.
      await user.click(screen.getByRole('button', { name: 'Take my edits back' }))
      expect(nameField()).toHaveValue('Drafted again')
      expect(screen.getByText(/before other edits were taken back/)).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Drop them' }))
      expect(screen.queryByText('Your unsaved edits are set aside')).not.toBeInTheDocument()
      expect(nameField()).toHaveValue('Drafted again')
    })

    it('and offers nothing back when a stored version makes way for another', async () => {
      const { user } = await openEditor()
      await loadFirstVersion(user)
      await choose(user, 'Version history')
      await user.click(await screen.findByRole('button', { name: 'Load version 2 into the editor' }))
      await waitFor(() => expect(nameField()).toHaveValue('Two'))
      expect(screen.queryByText('Your unsaved edits are set aside')).not.toBeInTheDocument()
    })

    it('and asks nothing when a link names the current version, or when the reader stays with it', async () => {
      const { user, router } = await openEditor('/strategies/4?version=2')
      expect(nameField()).toHaveValue('Two')
      expect(screen.queryByText(/The link leads to version/)).not.toBeInTheDocument()

      await act(() => router.navigate('/strategies/4?version=1'))
      await user.click(await screen.findByRole('button', { name: 'Go on with version 2' }))
      expect(screen.queryByText(/The link leads to version/)).not.toBeInTheDocument()
      expect(nameField()).toHaveValue('Two')
    })

    it('keeps the idea and the draft of the AI builder while another view is open', async () => {
      const { user } = await openEditor()
      await generateDraft(user)
      await user.click(screen.getByRole('tab', { name: 'Form' }))
      await user.click(screen.getByRole('tab', { name: 'AI builder' }))
      expect(screen.getByRole('textbox', { name: 'Idea' })).toHaveValue('Buy the trend')
      expect(screen.getByRole('button', { name: 'Accept into editor' })).toBeInTheDocument()
    })

    it('goes on with all of it when the first save gives a new strategy its address', async () => {
      const { user, calls } = await openEditor('/strategies/new')
      await append(user, nameField(), ' edited')
      await acceptDraft(user)
      await user.click(screen.getByRole('button', { name: 'Save strategy' }))
      expect(await screen.findByText('Version 1')).toBeInTheDocument()
      expect(calls.find((call) => call.method === 'POST' && call.path === '/strategies')?.body).toMatchObject({ spec: { name: 'Drafted' }, source: 'ai' })
      expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument()
      expect(screen.getByRole('textbox', { name: 'Idea' })).toHaveValue('Buy the trend')
      expect(screen.getByText(/They were made before the AI draft was loaded/)).toBeInTheDocument()

      // Leaving asks again, although the first save did not.
      await user.click(screen.getByRole('link', { name: 'Strategies' }))
      const question = await screen.findByRole('alertdialog', { name: 'Discard the unsaved changes?' })
      await user.click(within(question).getByRole('button', { name: 'Keep editing' }))
      await user.click(await screen.findByRole('button', { name: 'Take my edits back' }))
      expect(nameField()).toHaveValue(`${STARTER_SPEC.name} edited`)
    })

    it('keeps what is typed in the settings when the strategy is read again', async () => {
      const { user, calls, strategy, queryClient } = await openEditor()
      await choose(user, 'Strategy settings')
      const libraryName = await screen.findByRole('textbox', { name: /Library name/ })
      await replaceText(user, libraryName, 'My trend')
      strategy.tries = 1
      await act(() => queryClient.refetchQueries({ queryKey: strategyKeys.detail(4), exact: true }))
      expect(await screen.findByText('Tried once')).toBeInTheDocument()
      expect(libraryName).toHaveValue('My trend')
      const save = screen.getByRole('button', { name: 'Save settings' })
      // The button of the form: Enter in a field presses it.
      expect(save).toHaveProperty('form', libraryName.closest('form'))
      await user.click(save)
      await waitFor(() => expect(calls.find((call) => call.method === 'PATCH')?.body).toMatchObject({ name: 'My trend' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    })
  })

  describe('the name of a saved strategy', () => {
    /** The strategy "My crossover" of the library, whose document is called "Crossover", with one field of the form changed. */
    async function saveWith(field: string, text: string) {
      const strategy = { id: 4, name: 'My crossover', description: '', version: 1, tags: [], visibility: 'private', archived: false, tries: 0, spec: { ...STARTER_SPEC, name: 'Crossover', universe: ['AAPL'] } }
      const calls = mockApi((call) => {
        if (call.path === '/quant/reference') return { body: reference }
        if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
        if (call.path === '/quant/validate') return { body: { valid: true, issues: [], normalized: null } }
        if (call.path === '/strategies/4') return { body: call.method === 'PATCH' ? { ...strategy, version: 2, ...(call.body as object) } : strategy }
        return undefined
      })
      renderRoutes([{ path: '/strategies/:strategyId', element: <StrategyEditorPage /> }], { path: '/strategies/4' })
      const user = userEvent.setup()
      await replaceText(user, await screen.findByRole('textbox', { name: field }), text)
      await user.click(screen.getByRole('button', { name: 'Save new version' }))
      const dialog = await screen.findByRole('dialog', { name: 'Save a new version' })
      const announced = dialog.textContent
      await user.click(within(dialog).getByRole('button', { name: 'Save version' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      return { announced, sent: calls.find((call) => call.method === 'PATCH')?.body }
    }

    it('follows the name in the form, and the dialog says so before', async () => {
      const { announced, sent } = await saveWith('Name', 'Gold crossover')
      expect(announced).toContain('The strategy is renamed to “Gold crossover”.')
      expect(sent).toMatchObject({ name: 'Gold crossover', spec: { name: 'Gold crossover' } })
      expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Gold crossover')
    })

    it('stays when only the rules change, also when the library knows it by another name', async () => {
      const { announced, sent } = await saveWith('Description', 'Buys strength')
      expect(announced).not.toContain('renamed')
      expect(sent).toMatchObject({ spec: { name: 'Crossover', description: 'Buys strength' } })
      expect(sent).not.toHaveProperty('name')
    })
  })

  it('asks before unsaved changes are left behind, and not after they were saved', async () => {
    mockApi((call) => {
      if (call.path === '/quant/reference') return { body: reference }
      if (call.path.endsWith('/openapi.json')) return { body: { paths: {} } }
      if (call.path === '/quant/validate') return { body: { valid: true, issues: [], normalized: null } }
      if (call.path === '/strategies' && call.method === 'POST') return { status: 201, body: { id: 4, name: 'Trend follower', version: 1, spec: (call.body as { spec: object }).spec } }
      return undefined
    })
    const { router } = renderRoutes(
      [
        { path: '/strategies/new', element: <StrategyEditor strategy={null} initialSpec={{ ...STARTER_SPEC, universe: ['AAPL'] }} /> },
        { path: '/strategies/:id', element: <p>Saved strategy</p> },
        { path: '/strategies', element: <p>Library</p> },
      ],
      { path: '/strategies/new' },
    )
    const user = userEvent.setup()
    const name = await screen.findByRole('textbox', { name: 'Name' })
    await append(user, name, ' two')
    // Switching the view is not leaving.
    await user.click(screen.getByRole('tab', { name: 'JSON' }))
    await user.click(screen.getByRole('tab', { name: 'Form' }))
    await user.click(screen.getByRole('link', { name: 'Strategies' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'Discard the unsaved changes?' })
    await user.click(within(dialog).getByRole('button', { name: 'Keep editing' }))
    expect(router.state.location.pathname).toBe('/strategies/new')
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue(`${STARTER_SPEC.name} two`)

    await user.click(screen.getByRole('button', { name: 'Save strategy' }))
    expect(await screen.findByText('Saved strategy')).toBeInTheDocument()
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('reports a syntax error of the JSON text and holds the form until it is fixed', async () => {
    const calls = mockEditorApi()
    renderEditor()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('tab', { name: 'JSON' }))
    const text = await screen.findByRole('textbox', { name: 'Strategy JSON' })
    await waitFor(() => expect(calls.some((call) => call.path === '/quant/validate')).toBe(true))
    const before = calls.filter((call) => call.path === '/quant/validate').length
    fireEvent.change(text, { target: { value: '{ "name": "Broken", ' } })
    expect(await screen.findByText(/The text is not a valid strategy document/)).toBeInTheDocument()
    expect(text).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('JSON does not parse')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save strategy' })).toBeDisabled()

    await user.click(screen.getByRole('tab', { name: 'Form' }))
    expect(await screen.findByText('The JSON text has a syntax error')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeDisabled()
    // Text that does not parse is never sent to the validator.
    await new Promise((resolve) => setTimeout(resolve, 600))
    expect(calls.filter((call) => call.path === '/quant/validate').length).toBe(before)
  })

  it('shows validation issues in the summary and under the field their path names, and moves the focus there', async () => {
    mockEditorApi((spec) =>
      spec.name === 'Bad'
        ? [
            { level: 'error', path: '$.sizing.value', message: 'The size must be between 0 and 1.', code: 'out_of_range' },
            { level: 'warning', path: '$.universe', message: 'One symbol gives little evidence.', code: 'small_universe' },
          ]
        : [],
    )
    renderEditor()
    const user = userEvent.setup()
    const panel = await screen.findByRole('region', { name: 'Validation' })
    expect(await within(panel).findByText('Valid', {}, { timeout: 3000 })).toBeInTheDocument()

    const name = screen.getByRole('textbox', { name: 'Name' })
    await replaceText(user, name, 'Bad')
    expect(await within(panel).findByText('1 error', {}, { timeout: 3000 })).toBeInTheDocument()
    const issues = within(panel).getByRole('list', { name: 'Validation issues' })
    expect(issues).toHaveTextContent('The size must be between 0 and 1.')
    expect(issues).toHaveTextContent('Sizing')
    expect(issues).toHaveTextContent('One symbol gives little evidence.')

    // The same messages sit beside the fields.
    const sizing = document.querySelector('[data-spec-path="$.sizing.value"]') as HTMLElement
    expect(sizing).toHaveTextContent('The size must be between 0 and 1.')
    const control = sizing.querySelector('input') as HTMLInputElement
    expect(control).toHaveAttribute('aria-invalid', 'true')
    expect(document.querySelector('[data-spec-path="$.universe"]')).toHaveTextContent('One symbol gives little evidence.')

    await user.click(within(issues).getByRole('button', { name: /Go to sizing/ }))
    await waitFor(() => expect(control).toHaveFocus())
  })
})
