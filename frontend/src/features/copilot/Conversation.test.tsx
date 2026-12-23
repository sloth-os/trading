/** The hand-over from the live turn to the stored history. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { Conversation } from './Conversation'

afterEach(() => vi.unstubAllGlobals())

const AT = '2026-12-18T10:00:00Z'
const row = (seq: number, role: string, text: string) => ({ id: seq, seq, role, text, parts: role === 'user' ? [] : [{ type: 'text', text }], stop_reason: role === 'user' ? '' : 'end_turn', error: '', usage: {}, created_at: AT })
const thread = { id: 9, title: '', archived: false, compacted: false, context: { world_id: 1, account_id: null, symbol: null, strategy_id: null }, created_at: AT, updated_at: AT, model: 'demo', provider_id: null, summary: '', summary_upto_seq: 0, trade_permission: 'propose' }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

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
    if (url.includes('/llm/')) return json([])
    return json({ items: [], next_cursor: null })
  })
  return { loads: () => loads, finishFirstLoad: () => finishFirstLoad(json({ ...thread, messages: [row(1, 'user', 'Buy 10 AAPL')] })) }
}

async function sendFirstMessage() {
  const user = userEvent.setup()
  renderRoutes([
    {
      path: '/',
      element: (
        <StaticSelectionProvider value={{}}>
          <Conversation threadId={null} onThreadCreated={() => undefined} />
        </StaticSelectionProvider>
      ),
    },
  ])
  await user.type(screen.getByLabelText('Message to the copilot'), 'Buy 10 AAPL{Enter}')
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
    if (url.includes('/llm/')) return json([])
    return json({ items: [], next_cursor: null })
  })
  renderRoutes([
    {
      path: '/',
      element: (
        <StaticSelectionProvider value={{ available: true, worldId: 2, accountId: null, isReplay: true }}>
          <Conversation threadId={9} onThreadCreated={() => undefined} />
        </StaticSelectionProvider>
      ),
    },
  ])
  await screen.findByText('Ask about the market, your account or a strategy')
  await userEvent.setup().type(screen.getByLabelText('Message to the copilot'), 'How is my account doing?{Enter}')
  await waitFor(() => expect(bodies).toHaveLength(1))
  expect(JSON.parse(bodies[0] as string).context).toMatchObject({ world_id: 2, account_id: null })
})

it('sends nothing before the selected world and account are known', async () => {
  const posted: string[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input)
    if ((input instanceof Request ? input.method : init?.method) === 'POST') posted.push(url)
    return url.includes('/llm/') ? json([]) : json({ items: [], next_cursor: null })
  })
  renderRoutes([{ path: '/', element: <StaticSelectionProvider value={{ available: true, loading: true }}><Conversation threadId={null} onThreadCreated={() => undefined} /></StaticSelectionProvider> }])
  await userEvent.setup().type(screen.getByLabelText('Message to the copilot'), 'Buy 10 AAPL{Enter}')
  expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Buy 10 AAPL' })).toBeDisabled()
  expect(screen.getByLabelText('Message to the copilot')).toHaveValue('Buy 10 AAPL')
  expect(posted).toEqual([])
})

it('keeps a conversation on screen when reading it again fails, and says so', async () => {
  let failing = false
  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input)
    if (url.includes('/chat/threads/9')) return failing ? json({ error: { code: 'unavailable', message: 'The server is restarting.', details: {} } }, 503) : json({ ...thread, messages: [row(1, 'user', 'How is AAPL?'), row(2, 'assistant', 'It closed higher.')] })
    if (url.includes('/llm/')) return json([])
    return json({ items: [], next_cursor: null })
  })
  const queryClient = createTestQueryClient()
  renderRoutes([{ path: '/', element: <StaticSelectionProvider value={{}}><Conversation threadId={9} onThreadCreated={() => undefined} /></StaticSelectionProvider> }], { queryClient })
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
    if (url.includes('/llm/')) return json([])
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
    return json(url.includes('/llm/') ? [] : { items: [], next_cursor: null })
  })
  renderRoutes([{ path: '/', element: <StaticSelectionProvider value={{}}><Conversation threadId={9} onThreadCreated={() => undefined} /></StaticSelectionProvider> }])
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
