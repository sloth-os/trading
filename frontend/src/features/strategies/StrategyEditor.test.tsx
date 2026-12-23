import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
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
