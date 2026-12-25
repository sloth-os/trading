import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiError, mockApi, type MockCall, type MockReply } from '@/features/trade/testing'
import { makeUser } from '@/test/render'

import { createQueryClient } from './query'
import { api, getCsrfToken, unwrap } from './api/client'
import { useEventStreamStatus } from './hooks/useEventStream'
import { SessionProvider, useSession } from './session'

class SilentSource {
  static latest: SilentSource | null = null
  onopen = null
  onerror: (() => void) | null = null
  constructor() {
    SilentSource.latest = this
  }
  addEventListener(): void {}
  close(): void {}
}

const alice = { user: makeUser({ id: 1, username: 'alice' }), csrf_token: 'token-alice' }
const bob = { user: makeUser({ id: 2, username: 'bob' }), csrf_token: 'token-bob' }

/** Shows who is signed in and one private read, with the actions the tests need. */
function Probe({ onFailure }: { onFailure: (error: unknown) => void }) {
  const { status, user, ended, signIn, signOut, changePassword, deleteAccount, updateProfile } = useSession()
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
      <p>password: {user?.must_change_password ? 'temporary' : 'own'}</p>
      <p>list of: {lists.data?.owner ?? 'nothing'}</p>
      <p>ended: {ended ? (ended.signedOut ? 'by the user' : 'elsewhere') : 'no'}</p>
      <button onClick={() => signIn({ username: 'alice', password: 'secret' }).catch(onFailure)}>Sign in</button>
      <button onClick={() => deleteAccount('secret').catch(onFailure)}>Delete account</button>
      <button onClick={() => signOut().catch(onFailure)}>Sign out</button>
      <button onClick={() => changePassword('temporary', 'chosen-by-herself').catch(onFailure)}>Change password</button>
      <button onClick={() => void updateProfile({ settings: { theme: 'dark' } }).catch(onFailure)}>Dark theme</button>
      <button onClick={() => void unwrap(api.POST('/api/v1/watchlists', { body: { name: 'New' } })).catch(onFailure)}>Create</button>
    </div>
  )
}

function setup(handler: (call: MockCall) => MockReply | Promise<MockReply>) {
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
    const reads = () => calls.filter((call) => call.path === '/watchlists').length
    const before = reads()
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(await screen.findByText('status: anonymous')).toBeInTheDocument()
    expect(screen.getByText('list of: nothing')).toBeInTheDocument()
    // The end of the event stream must not make a mounted view read private data again without a session.
    expect(reads()).toBe(before)
  })

  describe('without an answer to a request', () => {
    const lost = () => Promise.reject(new TypeError('Failed to fetch'))
    const nobody = apiError(401, 'not_authenticated', 'You are not signed in.')
    const press = (name: string) => userEvent.click(screen.getByRole('button', { name }))

    it.each(['Sign out', 'Delete account'])('the session is over when the server says so (%s)', async (action) => {
      let over = false
      const { onFailure } = setup((call) => {
        if (call.path === '/watchlists') return { body: { owner: 'alice' } }
        if (call.path === '/auth/me' && call.method === 'GET') return over ? nobody : { body: alice }
        over = true
        return lost()
      })
      await screen.findByText('list of: alice')
      await press(action)
      expect(await screen.findByText('ended: by the user')).toBeInTheDocument()
      expect(screen.getByText('status: anonymous')).toBeInTheDocument()
      expect(screen.getByText('list of: nothing')).toBeInTheDocument()
      expect(onFailure).not.toHaveBeenCalled()
    })

    it('a temporary password is replaced when the server asks for no other one', async () => {
      let replaced = false
      const { onFailure } = setup((call) => {
        if (call.path === '/watchlists') return { body: { owner: 'alice' } }
        if (call.path === '/auth/me') return { body: { ...alice, user: { ...alice.user, must_change_password: !replaced } } }
        replaced = true
        return lost()
      })
      await screen.findByText('password: temporary')
      await press('Change password')
      expect(await screen.findByText('password: own')).toBeInTheDocument()
      expect(onFailure).not.toHaveBeenCalled()
    })

    it('a password of their own may be the old one or the new one, and the page is read again', async () => {
      const { calls, onFailure } = setup((call) => (call.path === '/auth/password' ? lost() : { body: call.path === '/auth/me' ? alice : { owner: 'alice' } }))
      await screen.findByText('list of: alice')
      await press('Change password')
      await waitFor(() => expect(onFailure).toHaveBeenCalledWith(expect.objectContaining({ maybeDone: true })))
      expect(calls.filter((call) => call.path === '/watchlists')).toHaveLength(2)
    })

    it('somebody is signed in when there is a session', async () => {
      let started = false
      const { onFailure } = setup((call) => {
        if (call.path === '/watchlists') return { body: { owner: 'alice' } }
        if (call.path === '/auth/me') return started ? { body: alice } : nobody
        started = true
        return lost()
      })
      await screen.findByText('status: anonymous')
      await press('Sign in')
      expect(await screen.findByText('user: alice')).toBeInTheDocument()
      await waitFor(() => expect(onFailure).toHaveBeenCalled())
    })

    it('a visitor stays at the form when the server is gone', async () => {
      let gone = false
      const { onFailure } = setup((call) => {
        if (call.path === '/auth/me' && !gone) return nobody
        gone = true
        return lost()
      })
      await screen.findByText('status: anonymous')
      await press('Sign in')
      await waitFor(() => expect(onFailure).toHaveBeenCalled(), { timeout: 4_000 })
      expect(screen.getByText('status: anonymous')).toBeInTheDocument()
    })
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

  it('stays signed out when an answer from before the sign-out arrives late', async () => {
    let arrive = () => {}
    const late = new Promise<void>((resolve) => (arrive = resolve))
    let reads = 0
    const { user } = setup(async (call) => {
      if (call.path === '/auth/me') {
        reads += 1
        if (reads > 1) await late
        return { body: alice }
      }
      if (call.path === '/watchlists') return { body: { owner: 'alice' } }
      if (call.path === '/auth/logout') return { body: {} }
      return undefined
    })
    await screen.findByText('list of: alice')
    act(() => void window.dispatchEvent(new Event('focus')))
    await waitFor(() => expect(reads).toBe(2))
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(await screen.findByText('status: anonymous')).toBeInTheDocument()
    await act(async () => {
      arrive()
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(screen.getByText('status: anonymous')).toBeInTheDocument()
    expect(getCsrfToken()).toBeNull()
  })

  it('stays signed out when a change of the profile is answered after the sign-out', async () => {
    let answer: (reply: MockReply) => void = () => {}
    const { user } = setup((call) => {
      if (call.method === 'PATCH') return new Promise<MockReply>((resolve) => { answer = resolve })
      if (call.path === '/auth/me') return { body: alice }
      if (call.path === '/auth/logout') return { body: {} }
      return { body: { owner: 'alice' } }
    })
    await screen.findByText('user: alice')
    await user.click(screen.getByRole('button', { name: 'Dark theme' }))
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    await screen.findByText('status: anonymous')
    await act(async () => {
      answer({ body: alice.user })
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(screen.getByText('user: nobody')).toBeInTheDocument()
  })

  it('does not send a change that waited for its turn to the profile of the next user', async () => {
    let current = alice
    let answer: (reply: MockReply) => void = () => {}
    const { calls, onFailure, user } = setup((call) => {
      if (call.method === 'PATCH') return new Promise<MockReply>((resolve) => { answer = resolve })
      if (call.path === '/auth/me') return { body: current }
      return undefined
    })
    await screen.findByText('user: alice')
    await user.click(screen.getByRole('button', { name: 'Dark theme' }))
    await user.click(screen.getByRole('button', { name: 'Dark theme' }))
    current = bob
    act(() => void window.dispatchEvent(new Event('focus')))
    await screen.findByText('user: bob')
    await act(async () => {
      answer({ body: alice.user })
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(calls.filter((call) => call.method === 'PATCH')).toHaveLength(1)
    expect(onFailure).toHaveBeenCalledTimes(1)
    expect(screen.getByText('user: bob')).toBeInTheDocument()
  })

  it('leaves the temporary password of the next user alone when a change is answered after another sign-in', async () => {
    const temporary = (me: typeof alice) => ({ ...me, user: { ...me.user, must_change_password: true } })
    let current = temporary(alice)
    let answer: (reply: MockReply) => void = () => {}
    const { user } = setup((call) => {
      if (call.path === '/auth/me') return { body: current }
      if (call.path === '/auth/password') return new Promise<MockReply>((resolve) => { answer = resolve })
      return undefined
    })
    await screen.findByText('password: temporary')
    await user.click(screen.getByRole('button', { name: 'Change password' }))
    current = temporary(bob)
    act(() => void window.dispatchEvent(new Event('focus')))
    await screen.findByText('user: bob')
    await act(async () => {
      answer({ body: { revoked_sessions: 0, revoked_tokens: 0 } })
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(screen.getByText('password: temporary')).toBeInTheDocument()
  })

  it('opens the event stream only after a temporary password was replaced', async () => {
    SilentSource.latest = null
    const { user } = setup((call) => {
      if (call.path === '/auth/me') return { body: { ...alice, user: { ...alice.user, must_change_password: true } } }
      if (call.path === '/auth/password') return { body: { revoked: 0 } }
      return undefined
    })
    await screen.findByText('password: temporary')
    expect(SilentSource.latest).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Change password' }))
    expect(await screen.findByText('password: own')).toBeInTheDocument()
    expect(SilentSource.latest).not.toBeNull()
    expect(getCsrfToken()).toBe('token-alice')
  })

  it('notices that another tab signed in with a temporary password', async () => {
    let temporary = false
    const { user } = setup((call) => {
      if (call.path === '/auth/me') return { body: { ...alice, user: { ...alice.user, must_change_password: temporary } } }
      if (call.method === 'POST') return apiError(403, 'password_change_required', 'Choose a new password before you continue.')
      return { body: { owner: 'alice' } }
    })
    await screen.findByText('list of: alice')
    temporary = true
    await user.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByText('password: temporary')).toBeInTheDocument()
  })

  it.each(['a list', 'the session itself'])('stays signed in when a request of the session before is refused after signing in again: %s', async (late) => {
    // The browser signed in again while the request was under way: its cookie was replaced, the new one is valid.
    let refuse = false
    const old = (part: string) => {
      const refused = refuse && part === late
      if (refused) refuse = false
      return refused
    }
    const calls = mockApi((call) => {
      if (call.path === '/auth/me') return old('the session itself') ? apiError(401, 'not_authenticated', 'Sign in to continue.') : { body: alice }
      if (call.path === '/watchlists') return old('a list') ? apiError(401, 'not_authenticated', 'Sign in to continue.') : { body: { owner: 'alice' } }
      return undefined
    })
    const client = createQueryClient()
    const seen: string[] = []
    render(
      <QueryClientProvider client={client}>
        <SessionProvider>
          <Probe onFailure={vi.fn()} />
        </SessionProvider>
      </QueryClientProvider>,
    )
    await screen.findByText('list of: alice')
    const before = calls.filter((call) => call.path === '/auth/me').length
    const watching = new MutationObserver(() => seen.push(document.body.textContent ?? ''))
    watching.observe(document.body, { childList: true, characterData: true, subtree: true })
    refuse = true
    if (late === 'a list') await act(() => client.invalidateQueries({ queryKey: ['watchlists'] }))
    else act(() => void window.dispatchEvent(new Event('focus')))
    await waitFor(() => expect(calls.filter((call) => call.path === '/auth/me').length).toBeGreaterThan(before))
    await act(() => new Promise((resolve) => setTimeout(resolve, 30)))
    watching.disconnect()
    expect(refuse).toBe(false)
    expect(seen.filter((text) => text.includes('anonymous'))).toEqual([])
    expect(screen.getByText('user: alice')).toBeInTheDocument()
    expect(screen.getByText('list of: alice')).toBeInTheDocument()
  })

  it('signs out an idle tab whose session was revoked: the server ends its event stream', async () => {
    let revoked = false
    setup((call) => {
      if (revoked) return apiError(401, 'not_authenticated', 'Sign in to continue.')
      if (call.path === '/auth/me') return { body: alice }
      if (call.path === '/watchlists') return { body: { owner: 'alice' } }
      return undefined
    })
    await screen.findByText('list of: alice')
    revoked = true
    act(() => SilentSource.latest?.onerror?.())
    expect(await screen.findByText('status: anonymous')).toBeInTheDocument()
    expect(screen.getByText('list of: nothing')).toBeInTheDocument()
  })
})
