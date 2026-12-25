/** The hand-over from the live turn to the stored history. */
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useParams } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StaticSelectionProvider, type SelectionValue } from '@/app/selection'
import { createTestQueryClient, makeUser, renderRoutes } from '@/test/render'

import { Conversation, type ConversationProps } from './Conversation'
import { clearDrafts } from './drafts'

afterEach(() => {
  vi.unstubAllGlobals()
  clearDrafts()
})

const AT = '2026-12-18T10:00:00Z'
const row = (seq: number, role: string, text: string) => ({ id: seq, seq, role, text, parts: role === 'user' ? [] : [{ type: 'text', text }], stop_reason: role === 'user' ? '' : 'end_turn', error: '', usage: {}, created_at: AT })
const thread = { id: 9, title: '', archived: false, compacted: false, context: { world_id: 1, account_id: null, symbol: null, strategy_id: null }, created_at: AT, updated_at: AT, model: '', provider_id: null as number | null, summary: '', summary_upto_seq: 0, trade_permission: 'propose' }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
const demo = { id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }
const session = { user: makeUser() }

function open(props: Partial<ConversationProps> = {}, { selection = {}, queryClient }: { selection?: Partial<SelectionValue>; queryClient?: ReturnType<typeof createTestQueryClient> } = {}) {
  const element = (
    <StaticSelectionProvider value={selection}>
      <Conversation threadId={null} onThreadCreated={() => undefined} onThreadGone={() => undefined} {...props} />
    </StaticSelectionProvider>
  )
  return renderRoutes([{ path: '/', element }], { session, queryClient })
}

/** The turn is streamed while the first load of the thread is open; `reload` answers every load of the thread after the first, which ends with `finishFirstLoad`. */
function stubServer(reload: () => Response) {
  let loads = 0
  let finishFirstLoad: (response: Response) => void = () => undefined
  const firstLoad = new Promise<Response>((resolve) => {
    finishFirstLoad = resolve
  })
  let firstLoadStarted: () => void = () => undefined
  const loading = new Promise<void>((resolve) => {
    firstLoadStarted = resolve
  })
  const sse = [
    ['message.start', { message_id: 2, provider: { id: null, name: 'Demo', demo: true }, model: 'demo' }],
    ['text.delta', { text: 'I prepared a proposal.' }],
    ['message.end', { stop_reason: 'end_turn', model: 'demo' }],
  ]
    .map(([event, data]) => `event: ${String(event)}\ndata: ${JSON.stringify(data)}\n\n`)
    .join('')
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input)
    const method = input instanceof Request ? input.method : (init?.method ?? 'GET')
    if (url.includes('/chat/threads/9/messages')) {
      await loading
      return new Response(sse, { headers: { 'content-type': 'text/event-stream' } })
    }
    if (url.includes('/chat/threads/9')) {
      loads += 1
      firstLoadStarted()
      return loads === 1 ? firstLoad : reload()
    }
    if (url.includes('/chat/threads') && method === 'POST') return json(thread, 201)
    if (url.includes('/llm/')) return json([demo])
    return json({ items: [], next_cursor: null })
  })
  return { loads: () => loads, finishFirstLoad: () => finishFirstLoad(json({ ...thread, messages: [row(1, 'user', 'Buy 10 AAPL')] })) }
}

async function sendFirstMessage() {
  const user = userEvent.setup()
  open()
  await user.type(screen.getByLabelText('Message to the copilot'), 'Buy 10 AAPL')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled())
  await user.keyboard('{Enter}')
}

it('loads the finished turn even when the first load of the new thread was still running at its end', async () => {
  const server = stubServer(() => json({ ...thread, messages: [row(1, 'user', 'Buy 10 AAPL'), row(2, 'assistant', 'I prepared a proposal.')] }))
  await sendFirstMessage()
  await waitFor(() => expect(server.loads()).toBe(2))
  // The stale load (only the user's message) arrives last and must not win.
  await act(async () => server.finishFirstLoad())
  await waitFor(() => expect(screen.queryByTestId('live-turn')).not.toBeInTheDocument())
  expect(screen.getByText('I prepared a proposal.')).toBeInTheDocument()
  expect(screen.getAllByText('Buy 10 AAPL', { selector: 'p' })).toHaveLength(1)
})

it('keeps the live answer while the stored history holds only the message of the user', async () => {
  const server = stubServer(() => json({ ...thread, messages: [row(1, 'user', 'Buy 10 AAPL')] }))
  await sendFirstMessage()
  await waitFor(() => expect(server.loads()).toBe(2))
  await act(async () => server.finishFirstLoad())
  expect(await screen.findByText('I prepared a proposal.')).toBeInTheDocument()
  expect(screen.getByTestId('live-turn')).toBeInTheDocument()
  expect(screen.getAllByText('Buy 10 AAPL', { selector: 'p' })).toHaveLength(1)
})

it("does not send the thread's earlier account along with a world in which no account is selected", async () => {
  const bodies: string[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input)
    if (url.includes('/chat/threads/9/messages')) {
      bodies.push(input instanceof Request ? await input.text() : String(init?.body))
      return new Response('event: message.end\ndata: {"stop_reason":"end_turn","model":"demo"}\n\n', { headers: { 'content-type': 'text/event-stream' } })
    }
    if (url.includes('/chat/threads/9')) return json({ ...thread, context: { ...thread.context, world_id: 1, account_id: 12 }, messages: [] })
    if (url.includes('/llm/')) return json([demo])
    return json({ items: [], next_cursor: null })
  })
  open({ threadId: 9 }, { selection: { available: true, worldId: 2, accountId: null, isReplay: true } })
  await screen.findByText('Ask about the market, your account or a strategy')
  await userEvent.setup().type(screen.getByLabelText('Message to the copilot'), 'How is my account doing?{Enter}')
  await waitFor(() => expect(bodies).toHaveLength(1))
  expect(JSON.parse(bodies[0] as string).context).toMatchObject({ world_id: 2, account_id: null })
})

const world = { id: 2, name: 'Old days', kind: 'replay' } as SelectionValue['world']
const lost = new Error('offline')

it.each<[string, Partial<SelectionValue>, string]>([
  ['still loading', { available: true, loading: true }, 'loading the account…'],
  ['worlds missing', { available: false, error: lost }, 'Your worlds could not be loaded.'],
  ['accounts missing', { available: true, world, worldId: 2, error: lost }, 'Your accounts could not be loaded.'],
])('sends nothing before the selected world and account are known: %s', async (_, selection, says) => {
  const posted: string[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input)
    if ((input instanceof Request ? input.method : init?.method) === 'POST') posted.push(url)
    return url.includes('/llm/') ? json([demo]) : json({ items: [], next_cursor: null })
  })
  const retry = vi.fn()
  open({}, { selection: { ...selection, retry } })
  expect(await screen.findByText('Demo model (not an LLM)')).toBeInTheDocument()
  expect(screen.getByText(says)).toBeInTheDocument()
  expect(screen.queryByText('no account selected')).not.toBeInTheDocument()
  await userEvent.setup().type(screen.getByLabelText('Message to the copilot'), 'Buy 10 AAPL{Enter}')
  expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Buy 10 AAPL' })).toBeDisabled()
  expect(screen.getByLabelText('Message to the copilot')).toHaveValue('Buy 10 AAPL')
  expect(posted).toEqual([])
  if (!selection.error) return
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(retry).toHaveBeenCalledTimes(1)
})

it('keeps a conversation on screen when reading it again fails, and says so', async () => {
  let failing = false
  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input)
    if (url.includes('/chat/threads/9')) return failing ? json({ error: { code: 'unavailable', message: 'The server is restarting.', details: {} } }, 503) : json({ ...thread, messages: [row(1, 'user', 'How is AAPL?'), row(2, 'assistant', 'It closed higher.')] })
    if (url.includes('/llm/')) return json([demo])
    return json({ items: [], next_cursor: null })
  })
  const queryClient = createTestQueryClient()
  open({ threadId: 9 }, { queryClient })
  expect(await screen.findByText('It closed higher.')).toBeInTheDocument()
  failing = true
  await act(() => queryClient.refetchQueries())
  expect(await screen.findByText(/Could not refresh/)).toBeInTheDocument()
  expect(screen.getByText('It closed higher.')).toBeInTheDocument()
})

it('keeps what is typed while the conversation of the first message is being created', async () => {
  let create: () => void = () => undefined
  const created = new Promise<Response>((resolve) => {
    create = () => resolve(json(thread, 201))
  })
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input)
    const method = input instanceof Request ? input.method : (init?.method ?? 'GET')
    if (url.includes('/chat/threads/9/messages')) return new Response('event: message.end\ndata: {"stop_reason":"end_turn","model":"demo"}\n\n', { headers: { 'content-type': 'text/event-stream' } })
    if (url.includes('/chat/threads/9')) return json({ ...thread, messages: [row(1, 'user', 'Buy 10 AAPL')] })
    if (url.includes('/chat/threads') && method === 'POST') return created
    if (url.includes('/llm/')) return json([demo])
    return json({ items: [], next_cursor: null })
  })
  await sendFirstMessage()
  const field = screen.getByLabelText('Message to the copilot')
  await userEvent.setup().type(field, ' And MSFT?')
  await act(async () => create())
  await waitFor(() => expect(field).toHaveValue(' And MSFT?'))
})

it('keeps the end in view whatever is added to it, unless the reader has scrolled up', async () => {
  const resized = new Set<() => void>()
  vi.stubGlobal('ResizeObserver', class {
    constructor(private readonly callback: () => void) {}
    observe(): void {
      resized.add(this.callback)
    }
    unobserve(): void {}
    disconnect(): void {}
  })
  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input)
    if (url.includes('/chat/threads/9')) return json({ ...thread, messages: [row(1, 'user', 'How is AAPL?'), row(2, 'assistant', 'It closed higher.')] })
    return json(url.includes('/llm/') ? [demo] : { items: [], next_cursor: null })
  })
  open({ threadId: 9 })
  await screen.findByText('It closed higher.')
  const log = screen.getByRole('log')
  let height = 0
  Object.defineProperties(log, { scrollHeight: { get: () => height }, clientHeight: { value: 300 } })
  const grow = (to: number) => {
    height = to
    for (const callback of resized) callback()
  }
  grow(900)
  expect(log.scrollTop).toBe(900)
  // The event of that scrolling can arrive after more was added below: nobody has scrolled up.
  height = 1200
  fireEvent.scroll(log, { target: { scrollTop: 600 } })
  grow(1200)
  expect(log.scrollTop).toBe(1200)
  fireEvent.scroll(log, { target: { scrollTop: 900 } })
  fireEvent.scroll(log, { target: { scrollTop: 200 } })
  grow(1500)
  expect(log.scrollTop).toBe(200)
  fireEvent.scroll(log, { target: { scrollTop: 1190 } })
  grow(1800)
  expect(log.scrollTop).toBe(1800)
})

const own = { ...demo, id: 2, name: 'My endpoint', demo: false, system: false, is_default: true, default_model: 'large' }
const refused = (code: string, message: string, status = 409) => json({ error: { code, message, details: {} } }, status)
const frame = (event: string, data: unknown) => new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)

/** Conversation 9 on a server that keeps what it takes. `answer` replies to a message; `say` goes on with an answer that is open. */
function serve({ answer, providers = [demo], detail = thread, stored = [row(1, 'user', 'How is AAPL?'), row(2, 'assistant', 'It closed higher.')] }: { answer?: () => Response; providers?: unknown[]; detail?: typeof thread; stored?: ReturnType<typeof row>[] } = {}) {
  const calls: { method: string; path: string; body: Record<string, unknown> }[] = []
  let gone = false
  let out: ReadableStreamDefaultController<Uint8Array> | null = null
  const stream = () =>
    new Response(new ReadableStream<Uint8Array>({ start: (controller) => { out = controller; controller.enqueue(frame('status', { stage: 'calling_model' })) } }), { headers: { 'content-type': 'text/event-stream' } })
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : new Request(new URL(String(input), window.location.origin), init)
    const { pathname } = new URL(request.url)
    const path = pathname.replace('/api/v1', '')
    const body = request.method === 'POST' || request.method === 'PATCH' ? JSON.parse((await request.text()) || '{}') : {}
    if (gone) throw new TypeError('Failed to fetch')
    if (request.method !== 'GET') calls.push({ method: request.method, path, body })
    if (path === '/chat/threads/9/messages') return (answer ?? stream)()
    if (path === '/chat/threads' && request.method === 'POST') return json({ ...detail, provider_id: body.provider_id, model: body.model ?? '' }, 201)
    if (path === '/chat/threads/9') return request.method === 'DELETE' ? new Response(null, { status: 204 }) : json({ ...detail, messages: stored })
    if (path === '/llm/providers') return json(providers)
    return json({ items: [], next_cursor: null })
  })
  return {
    calls,
    /** From now on there is no server. */
    leave: () => {
      gone = true
    },
    sent: () => calls.filter((call) => call.path.endsWith('/messages')).map((call) => call.body),
    say: (event: string, data: unknown) => act(async () => out?.enqueue(frame(event, data))),
    end: () =>
      act(async () => {
        stored.push(row(3, 'user', 'And MSFT?'), row(4, 'assistant', 'It closed lower.'))
        out?.enqueue(frame('message.end', { stop_reason: 'end_turn', model: 'demo' }))
        out?.close()
      }),
  }
}

const field = () => screen.getByLabelText('Message to the copilot')
const sendButton = () => screen.getByRole('button', { name: 'Send' })
async function write(text: string) {
  await userEvent.type(field(), text)
  await waitFor(() => expect(sendButton()).toBeEnabled())
}
async function send(text: string) {
  await write(text)
  await userEvent.keyboard('{Enter}')
}

describe('Send and Stop', () => {
  it('sends once on a double click, and the answer goes on', async () => {
    const server = serve()
    open({ threadId: 9 })
    await screen.findByText('It closed higher.')
    await write('And MSFT?')
    await userEvent.dblClick(sendButton())
    expect(await screen.findByRole('button', { name: 'Stop' })).toBeInTheDocument()
    expect(sendButton()).toBeDisabled()
    await server.end()
    expect(await screen.findByText('It closed lower.')).toBeInTheDocument()
    expect(server.sent()).toHaveLength(1)
    expect(screen.queryByText(/Stopped\./)).not.toBeInTheDocument()
  })

  it('stops the answer and leaves the next question in the field, also on a double click', async () => {
    const server = serve()
    open({ threadId: 9 })
    await screen.findByText('It closed higher.')
    await send('And MSFT?')
    await userEvent.type(field(), 'And what about')
    await userEvent.dblClick(screen.getByRole('button', { name: 'Stop' }))
    expect(await screen.findByText(/Stopped\./)).toBeInTheDocument()
    expect(field()).toHaveValue('And what about')
    expect(server.sent()).toHaveLength(1)
  })
})

it('says that the model gave no answer, at once and in the stored conversation', async () => {
  const stored = [row(1, 'user', 'How is AAPL?'), row(2, 'assistant', 'It closed higher.')]
  serve({
    stored,
    answer: () => {
      stored.push(row(3, 'user', 'And MSFT?'), { ...row(4, 'assistant', ''), parts: [] })
      return new Response('event: message.end\ndata: {"stop_reason":"end_turn","model":"demo"}\n\n', { headers: { 'content-type': 'text/event-stream' } })
    },
  })
  open({ threadId: 9 })
  await screen.findByText('It closed higher.')
  expect(screen.queryByText(/ended here without an answer/)).not.toBeInTheDocument()
  await send('And MSFT?')
  await waitFor(() => expect(screen.queryByTestId('live-turn')).not.toBeInTheDocument())
  expect(screen.getAllByText('The model ended here without an answer. Ask once more, or choose another model.')).toHaveLength(1)
})

describe('a message that is refused', () => {
  it('goes back into the field, in front of what was typed since, and the page says why', async () => {
    let refuse: () => void = () => undefined
    const reply = new Promise<Response>((resolve) => {
      refuse = () => resolve(refused('llm_quota_exceeded', 'Your daily allowance on the shared model is used up.', 429))
    })
    const server = serve({ answer: () => reply as unknown as Response })
    open({ threadId: 9 })
    await screen.findByText('It closed higher.')
    await send('And MSFT?')
    await waitFor(() => expect(field()).toHaveValue(''))
    await userEvent.type(field(), 'Then TSLA')
    await act(async () => refuse())
    expect(await screen.findByText('Your daily allowance on the shared model is used up.')).toBeInTheDocument()
    expect(field()).toHaveValue('And MSFT?\nThen TSLA')
    expect(screen.queryByTestId('live-turn')).not.toBeInTheDocument()
    // It can be sent again, and the notice goes with that.
    await waitFor(() => expect(sendButton()).toBeEnabled())
    await userEvent.click(sendButton())
    await waitFor(() => expect(server.sent().map((body) => body.text)).toEqual(['And MSFT?', 'And MSFT?\nThen TSLA']))
  })

  it('leaves no empty conversation behind when it was the first one', async () => {
    const created = vi.fn()
    const server = serve({ answer: () => refused('llm_quota_exceeded', 'Your daily allowance on the shared model is used up.', 429) })
    open({ onThreadCreated: created })
    await write('Hello')
    await userEvent.click(sendButton())
    expect(await screen.findByText('Your daily allowance on the shared model is used up.')).toBeInTheDocument()
    expect(field()).toHaveValue('Hello')
    await waitFor(() => expect(server.calls.at(-1)).toMatchObject({ method: 'DELETE', path: '/chat/threads/9' }))
    expect(created).not.toHaveBeenCalled()
  })

  it('waits in a new conversation when this one was deleted meanwhile', async () => {
    serve({ answer: () => refused('thread_not_found', 'Thread not found.', 404) })
    const gone = vi.fn()
    open({ threadId: 9, onThreadGone: gone })
    await screen.findByText('It closed higher.')
    await send('And MSFT?')
    await waitFor(() => expect(gone).toHaveBeenCalled())
    cleanup()
    open()
    expect(field()).toHaveValue('And MSFT?')
  })
})

describe('a message without an answer', () => {
  const lost = () => Promise.reject(new TypeError('Failed to fetch')) as unknown as Response

  it('belongs to the conversation when the server has it, also as the first one', async () => {
    for (const threadId of [9, null]) {
      const created = vi.fn()
      const stored = threadId ? [row(1, 'user', 'How is AAPL?'), row(2, 'assistant', 'It closed higher.')] : []
      const server = serve({
        stored,
        answer: () => {
          stored.push(row(3, 'user', 'And MSFT?'))
          return lost()
        },
      })
      open({ threadId, onThreadCreated: created })
      if (threadId) await screen.findByText('It closed higher.')
      await send('And MSFT?')
      expect(await screen.findByText(/The connection closed before the answer was complete/)).toBeInTheDocument()
      expect(field()).toHaveValue('')
      expect(screen.queryByText('The message was not sent')).not.toBeInTheDocument()
      expect(created.mock.calls).toEqual(threadId ? [] : [[9]])
      expect(server.calls.filter((call) => call.method === 'DELETE')).toEqual([])
      cleanup()
      clearDrafts()
    }
  })

  it('goes back into the field when the server does not have it', async () => {
    const server = serve({ answer: lost })
    open()
    await send('How is AAPL doing?')
    expect(await screen.findByText('The message was not sent')).toBeInTheDocument()
    expect(screen.getByText(/Could not reach the server/)).toBeInTheDocument()
    expect(field()).toHaveValue('How is AAPL doing?')
    await waitFor(() => expect(server.calls.at(-1)).toMatchObject({ method: 'DELETE', path: '/chat/threads/9' }))
  })

  it('may have arrived when the conversation cannot be read either: both are kept', async () => {
    const created = vi.fn()
    const server = serve({
      answer: () => {
        server.leave()
        return lost()
      },
    })
    open({ onThreadCreated: created })
    await send('And MSFT?')
    expect(await screen.findByText('No answer from the server')).toBeInTheDocument()
    expect(screen.getByText(/The message may have arrived all the same/)).toBeInTheDocument()
    expect(screen.queryByText('The message was not sent')).not.toBeInTheDocument()
    expect(field()).toHaveValue('And MSFT?')
    expect(created).toHaveBeenCalledWith(9)
    expect(server.calls.filter((call) => call.method === 'DELETE')).toEqual([])
  })
})

describe('who answers', () => {
  const chosen = { ...thread, provider_id: 3 }
  const off = { ...own, id: 3, name: 'Work endpoint', enabled: false, is_default: false }

  it('is said before anything is sent when the chosen provider is disabled, and the message goes to no other one', async () => {
    const server = serve({ providers: [demo, own, off], detail: chosen })
    open({ threadId: 9 })
    expect(await screen.findByText(/“Work endpoint” is disabled: My endpoint answers instead\./)).toBeInTheDocument()
    expect(screen.getByText('Answers come from My endpoint')).toBeInTheDocument()
    await send('And MSFT?')
    await waitFor(() => expect(server.sent()).toHaveLength(1))
    expect(server.sent()[0]).toMatchObject({ expected_provider_id: 2 })
  })

  it('is nobody without a default: nothing can be sent', async () => {
    const server = serve({ providers: [{ ...own, is_default: false }] })
    open({ threadId: 9 })
    expect(await screen.findByText(/No model provider answers by default\./)).toBeInTheDocument()
    await userEvent.type(field(), 'And MSFT?{Enter}')
    expect(sendButton()).toBeDisabled()
    expect(server.sent()).toHaveLength(0)
  })

  it('is asked again when the server names another one, and the message stays', async () => {
    const providers = [demo, own]
    serve({ providers, answer: () => refused('provider_changed', 'By now Demo would answer, not the model provider named before. Nothing was sent.') })
    open({ threadId: 9 })
    expect(await screen.findByText('Answers come from My endpoint')).toBeInTheDocument()
    await write('And MSFT?')
    providers.pop()
    await userEvent.click(sendButton())
    expect(await screen.findByText(/Nothing was sent\./)).toBeInTheDocument()
    expect(field()).toHaveValue('And MSFT?')
    expect(await screen.findByText('Demo model (not an LLM)')).toBeInTheDocument()
  })
})

describe('the view', () => {
  const tool = { ...row(2, 'assistant', ''), parts: [{ type: 'tool_call', id: 'a', name: 'get_quotes', args: { symbols: ['AAPL'] } }, { type: 'tool_result', tool_call_id: 'a', name: 'get_quotes', content: '{"price":1}' }, { type: 'text', text: 'It closed higher.' }] }

  function layout() {
    const resized = new Set<() => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly callback: () => void) {}
      observe(): void {
        resized.add(this.callback)
      }
      unobserve(): void {}
      disconnect(): void {}
    })
    let height = 0
    const measured = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(() => height)
    const shown = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(300)
    return {
      grow: (to: number) => act(() => {
        height = to
        for (const callback of resized) callback()
      }),
      restore: () => {
        measured.mockRestore()
        shown.mockRestore()
      },
    }
  }

  it('stays where a tool call is opened', async () => {
    const page = layout()
    vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.includes('/chat/threads/9')) return json({ ...thread, messages: [row(1, 'user', 'How is AAPL?'), tool] })
      return json(url.includes('/llm/') ? [demo] : { items: [], next_cursor: null })
    })
    open({ threadId: 9 })
    await screen.findByText('It closed higher.')
    page.grow(900)
    const log = screen.getByRole('log')
    expect(log.scrollTop).toBe(900)
    fireEvent.click(screen.getByText('Get quotes'))
    page.grow(1300)
    expect(log.scrollTop).toBe(900)
    page.restore()
  })

  it('opens another conversation at its end, wherever the reader was before', async () => {
    const page = layout()
    vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      const id = /threads\/(\d+)/.exec(url)?.[1]
      if (id) return json({ ...thread, id: Number(id), messages: [row(1, 'user', `Question ${id}`)] })
      return json(url.includes('/llm/') ? [demo] : { items: [], next_cursor: null })
    })
    const At = () => <Conversation threadId={Number(useParams().id)} onThreadCreated={() => undefined} onThreadGone={() => undefined} />
    const { router } = renderRoutes([{ path: '/:id', element: <At /> }], { path: '/9', session })
    await screen.findByText('Question 9')
    await act(() => router.navigate('/10'))
    await screen.findByText('Question 10')
    page.grow(900)
    const log = screen.getByRole('log')
    fireEvent.scroll(log, { target: { scrollTop: 600 } })
    fireEvent.scroll(log, { target: { scrollTop: 100 } })
    // Conversation 9 is there at once: nothing grows that would bring its end into view.
    await act(() => router.navigate('/9'))
    expect(screen.getByText('Question 9')).toBeInTheDocument()
    expect(log.scrollTop).toBe(900)
    page.restore()
  })
})
