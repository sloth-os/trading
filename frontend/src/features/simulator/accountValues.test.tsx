import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { registerCoreInvalidations } from '@/app/providers'
import { eventStream } from '@/lib/stream/eventStream'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { registerSimulatorStreamRules } from '../trade/stream'
import { makeAccount, makeWorld, mockApi } from '../trade/testing'
import { AccountsPage } from './AccountsPage'
import { WorldClockControls } from './WorldClockControls'

class FakeEventSource {
  static last: FakeEventSource
  readyState = 1
  onopen: ((event: Event) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  constructor() {
    FakeEventSource.last = this
  }
  addEventListener(): void {}
  close(): void {}
}

const queryClient = createTestQueryClient()
let removeCore: () => void

beforeEach(() => {
  vi.stubGlobal('EventSource', FakeEventSource)
  registerSimulatorStreamRules()
  removeCore = registerCoreInvalidations()
  eventStream.start(queryClient)
  FakeEventSource.last.onopen?.(new Event('open'))
})
afterEach(() => {
  removeCore()
  eventStream.stop()
  queryClient.clear()
  vi.unstubAllGlobals()
})

const MOVED = { world_id: 2, name: 'Time machine', cursor_ts: '2024-01-04T00:00:00Z', now_ts: '2024-01-04T21:00:00Z', last_session: '2024-01-04', end: null, speed: 1, status: 'paused', phase: 'idle' }

it('shows the present values of the accounts after a session, a fill and a new price, and asks for them only while it is open', async () => {
  let equity = '100075.00'
  const calls = mockApi((call) => {
    if (call.path === '/accounts') return { body: { items: [makeAccount({ world_id: 2, equity })], next_cursor: null } }
    if (call.path === '/worlds') return { body: { items: [makeWorld()], next_cursor: null } }
    return undefined
  })
  const asked = () => calls.filter((call) => call.path === '/accounts').length
  const page = renderRoutes([{ path: '/', element: <AccountsPage /> }], { queryClient })
  expect(await screen.findByText(/100,075/)).toBeInTheDocument()
  equity = '100200.00'
  act(() => eventStream.dispatch('world', MOVED))
  expect(await screen.findByText(/100,200/)).toBeInTheDocument()
  equity = '100300.00'
  act(() => eventStream.dispatch('account', { account_id: 12, listed: false }))
  expect(await screen.findByText(/100,300/)).toBeInTheDocument()
  equity = '100350.00'
  act(() => eventStream.dispatch('quote', { world_id: 1, symbol: 'AAPL', price: 188, change_pct: 0.01, ts: '2026-03-03T15:00:00Z' }))
  expect(await screen.findByText(/100,350/)).toBeInTheDocument()
  expect(calls.filter((call) => call.path === '/worlds')).toHaveLength(1)

  page.unmount()
  const before = asked()
  equity = '100400.00'
  eventStream.dispatch('world', MOVED)
  await new Promise((resolve) => setTimeout(resolve, 100))
  expect(asked()).toBe(before)
  // Whoever comes back does not see the old value for long.
  renderRoutes([{ path: '/', element: <AccountsPage /> }], { queryClient })
  expect(await screen.findByText(/100,400/)).toBeInTheDocument()
})

it('does not ask again after a step whose event was here before the answer, and does when there was none', async () => {
  let told = true
  const world = makeWorld()
  const stepped = makeWorld({ now_ts: MOVED.now_ts, last_session: MOVED.last_session })
  const calls = mockApi((call) => {
    if (call.path === '/worlds/2') return { body: world }
    if (call.path === '/worlds/2/step') {
      if (told) eventStream.dispatch('world', MOVED)
      return { body: { steps: 1, finished: false, at_present: false, world: stepped } }
    }
    return undefined
  })
  const asked = () => calls.filter((call) => call.path === '/worlds/2').length
  renderRoutes([{ path: '/', element: <WorldClockControls worldId={2} /> }], { queryClient })
  const region = await screen.findByRole('region', { name: 'Clock of Time machine' })
  const button = await screen.findByRole('button', { name: 'Step 1 day' })
  await userEvent.click(button)
  await waitFor(() => expect(region).toHaveTextContent('Jan 4, 2024'))
  await waitFor(() => expect(button).toBeEnabled())
  expect(asked()).toBe(1)

  told = false
  stepped.now_ts = '2024-01-05T21:00:00Z'
  await userEvent.click(button)
  await waitFor(() => expect(asked()).toBe(2))
})
