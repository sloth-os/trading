import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiError, mockApi, type MockCall, type MockReply } from '@/features/trade/testing'
import { makeUser } from '@/test/render'

import { api, unwrap } from './api/client'
import { useEventStreamStatus } from './hooks/useEventStream'
import { SessionProvider, useSession } from './session'

class SilentSource {
  onopen = null
  onerror = null
  addEventListener(): void {}
  close(): void {}
}

const alice = { user: makeUser({ id: 1, username: 'alice' }), csrf_token: 'token-alice' }
const bob = { user: makeUser({ id: 2, username: 'bob' }), csrf_token: 'token-bob' }

/** Shows who is signed in and one private read, with the actions the tests need. */
function Probe({ onFailure }: { onFailure: (error: unknown) => void }) {
  const { status, user, signOut } = useSession()
  const stream = useEventStreamStatus()
  const lists = useQuery({
    queryKey: ['watchlists', 'list'],
    queryFn: async () => (await unwrap(api.GET('/api/v1/watchlists'))) as unknown as { owner: string },
    enabled: user !== null,
    staleTime: Infinity,
  })
  return (
    <div>
      <p>status: {status}</p>
      <p>user: {user?.username ?? 'nobody'}</p>
      <p>stream: {stream}</p>
      <p>list of: {lists.data?.owner ?? 'nothing'}</p>
      <button onClick={() => signOut().catch(onFailure)}>Sign out</button>
      <button onClick={() => void unwrap(api.POST('/api/v1/watchlists', { body: { name: 'New' } })).catch(onFailure)}>Create</button>
    </div>
  )
}

function setup(handler: (call: MockCall) => MockReply) {
  const calls = mockApi(handler)
  const onFailure = vi.fn()
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SessionProvider>
        <Probe onFailure={onFailure} />
      </SessionProvider>
    </QueryClientProvider>,
  )
  return { calls, onFailure, user: userEvent.setup() }
}

describe('session', () => {
  beforeEach(() => vi.stubGlobal('EventSource', SilentSource))
  afterEach(() => vi.unstubAllGlobals())

  it('does not claim a sign-out that the server did not confirm', async () => {
    let reachable = false
    const { calls, onFailure, user } = setup((call) => {
      if (call.path === '/auth/me') return { body: alice }
      if (call.path === '/watchlists') return { body: { owner: 'alice' } }
      if (call.path === '/auth/logout') return reachable ? { body: {} } : { status: 503, body: null }
      return undefined
    })
    await screen.findByText('user: alice')
    // The cookie is still valid: showing the sign-in page would leave the session open on this browser.
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    await waitFor(() => expect(onFailure).toHaveBeenCalledTimes(1))
    expect(screen.getByText('user: alice')).toBeInTheDocument()

    reachable = true
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(await screen.findByText('status: anonymous')).toBeInTheDocument()
    expect(screen.getByText('list of: nothing')).toBeInTheDocument()
    // The end of the event stream must not make a mounted view read private data again without a session.
    expect(calls.filter((call) => call.path === '/watchlists')).toHaveLength(1)
  })

  it('takes over the session another tab started, without the data of the previous user', async () => {
    let current = alice
    const { calls, onFailure, user } = setup((call) => {
      if (call.path === '/auth/me') return { body: current }
      if (call.path === '/watchlists' && call.method === 'GET') return { body: { owner: current.user.username } }
      if (call.path === '/watchlists') return apiError(403, 'csrf_failed', 'The CSRF token is missing or wrong.')
      return undefined
    })
    await screen.findByText('list of: alice')
    current = bob
    await user.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByText('user: bob')).toBeInTheDocument()
    expect(await screen.findByText('list of: bob')).toBeInTheDocument()
    // The refused request was made for the previous user, so it is reported and never repeated.
    expect(onFailure).toHaveBeenCalledTimes(1)
    expect(calls.filter((call) => call.method === 'POST' && call.path === '/watchlists')).toHaveLength(1)
  })
  it('reads the session again when the window gets the focus, also when it was never hidden', async () => {
    let current = alice
    setup((call) => {
      if (call.path === '/auth/me') return { body: current }
      if (call.path === '/watchlists') return { body: { owner: current.user.username } }
      return undefined
    })
    await screen.findByText('list of: alice')
    current = bob
    act(() => void window.dispatchEvent(new Event('focus')))
    expect(await screen.findByText('list of: bob')).toBeInTheDocument()
  })
})
