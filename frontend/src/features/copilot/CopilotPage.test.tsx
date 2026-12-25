import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { readSetting, settingKey, writeSetting } from '@/lib/hooks/useLocalSetting'
import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { CopilotPage } from './CopilotPage'
import { CopilotPanel } from './CopilotPanel'
import { clearDrafts, draftKey, readDraft, writeDraft } from './drafts'

afterEach(() => {
  vi.unstubAllGlobals()
  clearDrafts()
})

const AT = '2026-12-18T09:00:00Z'
const user = makeUser()
const demo = { id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }

/** A server with conversations 1 to `count`, newest first, 100 a page. */
function serve(count: number) {
  const talk = (id: number, title = `Talk ${id}`) => ({ id, title, archived: false, compacted: false, context: { world_id: 1, account_id: null, symbol: null, strategy_id: null }, created_at: AT, updated_at: AT, model: '', provider_id: null as number | null, summary: '', summary_upto_seq: 0, trade_permission: 'none' })
  let threads = Array.from({ length: count }, (_, index) => talk(count - index))
  let lost = false
  const calls = mockApi((call) => {
    if (call.path === '/llm/providers') return { body: [demo] }
    if (call.path === '/chat/threads' && call.method === 'POST') {
      threads = [talk(threads.length + 1, ''), ...threads]
      if (lost) return Promise.reject(new TypeError('Failed to fetch'))
      return { status: 201, body: threads[0] }
    }
    if (call.path === '/chat/threads') {
      const before = Number(call.query.get('cursor') ?? Infinity)
      const rows = threads.filter((thread) => String(thread.archived) === call.query.get('archived') && thread.id < before)
      const items = rows.slice(0, 100)
      return { body: { items, next_cursor: rows.length > 100 ? String(items.at(-1)?.id) : null } }
    }
    const id = Number(/^\/chat\/threads\/(\d+)$/.exec(call.path)?.[1])
    if (id) {
      if (call.method === 'PATCH') threads = threads.map((thread) => (thread.id === id ? { ...thread, ...(call.body as object) } : thread))
      const found = threads.find((thread) => thread.id === id)
      return found ? { body: { ...found, messages: [] } } : { status: 404, body: { error: { code: 'thread_not_found', message: 'Thread not found.' } } }
    }
    return { body: { items: [], next_cursor: null } }
  })
  return {
    calls,
    delete: (id: number) => (threads = threads.filter((thread) => thread.id !== id)),
    /** From now on nobody hears that a conversation was created. */
    lose: () => (lost = true),
  }
}

const session = { user }
const links = () => within(screen.getByRole('list', { name: 'Conversations' })).getAllByRole('link')
const page = (path: string) =>
  renderRoutes([{ path: '/ai/copilot/:threadId?', element: <StaticSelectionProvider value={{}}><CopilotPage /></StaticSelectionProvider> }], { path, session })

describe('the list of conversations', () => {
  it('leads to the oldest one, and the keyboard goes on at the first that was added', async () => {
    serve(230)
    page('/ai/copilot')
    await screen.findByRole('link', { name: /Talk 230/ })
    expect(links()).toHaveLength(100)
    await userEvent.click(screen.getByRole('button', { name: 'Show older ones' }))
    await waitFor(() => expect(links()).toHaveLength(200))
    screen.getByRole('button', { name: 'Show older ones' }).focus()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(links()).toHaveLength(230))
    expect(links().at(-1)).toHaveTextContent('Talk 1')
    expect(screen.queryByRole('button', { name: 'Show older ones' })).not.toBeInTheDocument()
    await waitFor(() => expect(links()[200]).toHaveFocus())
  })

  it('shows the empty conversation that was created without an answer, together with the notice', async () => {
    const server = serve(3)
    server.lose()
    page('/ai/copilot')
    await screen.findByRole('link', { name: /Talk 3/ })
    await userEvent.type(screen.getByLabelText('Message to the copilot'), 'Hello')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled())
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(await screen.findByText(/An empty conversation may have been created\./)).toBeInTheDocument()
    expect(links()).toHaveLength(4)
    expect(screen.getByLabelText('Message to the copilot')).toHaveValue('Hello')
  })

  it('keeps the keyboard at its place when a conversation is archived', async () => {
    serve(3)
    page('/ai/copilot/2')
    ;(await screen.findByRole('button', { name: 'Actions for Talk 2' })).focus()
    await userEvent.keyboard('{Enter}')
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Archive' }))
    await waitFor(() => expect(links()).toHaveLength(2))
    await waitFor(() => expect(screen.getByRole('list', { name: 'Conversations' })).toContainElement(document.activeElement as HTMLElement))
  })
})

describe('the docked copilot', () => {
  const stored = settingKey('copilot.panelThread', user.id)
  const panel = () =>
    renderRoutes([{ path: '/', element: <StaticSelectionProvider value={{}}><CopilotPanel onClose={() => undefined} /></StaticSelectionProvider> }], { session })
  const choice = () => screen.getByRole('combobox', { name: 'Conversation' })

  it('keeps a conversation that is older than the listed ones', async () => {
    writeSetting(stored, '5')
    serve(130)
    panel()
    await waitFor(() => expect(choice()).toHaveDisplayValue('Talk 5'))
    expect(within(choice()).getAllByRole('option')).toHaveLength(103)
    await userEvent.selectOptions(choice(), 'Show older ones')
    await waitFor(() => expect(within(choice()).getAllByRole('option')).toHaveLength(131))
    expect(choice()).toHaveDisplayValue('Talk 5')
    expect(within(choice()).queryByRole('option', { name: 'Show older ones' })).not.toBeInTheDocument()
  })

  it('starts a new conversation when the stored one was deleted, with what was written in it', async () => {
    writeSetting(stored, '5')
    const server = serve(9)
    server.delete(5)
    writeDraft(draftKey(user.id, 5), { text: 'And MSFT?' })
    panel()
    await waitFor(() => expect(choice()).toHaveDisplayValue('New conversation'))
    expect(await screen.findByLabelText('Message to the copilot')).toHaveValue('And MSFT?')
    expect(readDraft(draftKey(user.id, 5)).text).toBe('')
    expect(readSetting(stored)).toBeNull()
  })

  it('goes to the message field with a new conversation', async () => {
    writeSetting(stored, '5')
    serve(9)
    panel()
    await waitFor(() => expect(choice()).toHaveDisplayValue('Talk 5'))
    await act(async () => screen.getByRole('button', { name: 'New conversation' }).focus())
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByLabelText('Message to the copilot')).toHaveFocus())
  })
})
