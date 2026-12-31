import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { apiError, mockApi } from '@/features/trade/testing'
import { api, unwrap } from '@/lib/api/client'
import { useSession } from '@/lib/session'
import { createTestQueryClient, makeUser } from '@/test/render'
import { useConfirm, useToast } from '@/ui'

import { RequireAnonymous, RequireAuth } from './guards'
import { AppProviders } from './providers'

const users = { alice: makeUser({ id: 1, username: 'alice' }), bob: makeUser({ id: 2, username: 'bob' }) }
type Name = keyof typeof users

/** The open event stream of the page. */
class Source {
  static current: Source | null = null
  onerror: ((event: Event) => void) | null = null
  constructor() {
    Source.current = this
  }
  addEventListener(): void {}
  close(): void {
    if (Source.current === this) Source.current = null
  }
}

beforeEach(() => vi.stubGlobal('EventSource', Source))
afterEach(() => vi.unstubAllGlobals())

function Page({ name }: { name: string }) {
  const { signOut, deleteAccount } = useSession()
  const toast = useToast()
  const confirm = useConfirm()
  return (
    <>
      <p>{name}</p>
      <button onClick={() => toast.info('Bought 10 AAPL')}>Buy</button>
      <button onClick={() => void confirm({ title: 'Close the position in AAPL?' })}>Close</button>
      <button onClick={() => void deleteAccount('x').then(() => toast.success('Your account was deleted'))}>Leave for good</button>
      <button onClick={() => void signOut().catch(() => {})}>Sign out</button>
      <button onClick={() => void unwrap(api.GET('/api/v1/watchlists')).catch(() => {})}>Read</button>
    </>
  )
}

function SignIn() {
  const { signIn } = useSession()
  return (Object.keys(users) as Name[]).map((name) => (
    <button key={name} onClick={() => void signIn({ username: name, password: 'x' })}>
      Sign in as {name}
    </button>
  ))
}

function open(path: string) {
  let current: Name | null = 'alice'
  mockApi(async (call) => {
    const answer = () => (current ? { body: { user: users[current], csrf_token: `token-${current}` } } : apiError(401, 'not_authenticated', 'Sign in first.'))
    if (call.path === '/auth/me') return answer()
    if (call.path === '/auth/login') {
      current = (call.body as { username: Name }).username
      return answer()
    }
    if (call.path === '/auth/logout' || call.method === 'DELETE') {
      current = null
      // The server ends the streams of the session with it, and a page hears of that before it has the answer.
      Source.current?.onerror?.(new Event('error'))
      await new Promise((done) => setTimeout(done, 20))
      return { body: {} }
    }
    return current ? { body: {} } : apiError(401, 'not_authenticated', 'Sign in first.')
  })
  const router = createMemoryRouter(
    [
      { element: <RequireAnonymous />, children: [{ path: '/sign-in', element: <SignIn /> }] },
      { element: <RequireAuth />, children: [{ path: '/', element: <Page name="Dashboard" /> }, { path: '/bots/:id', element: <Page name="Bot" /> }] },
    ],
    { initialEntries: [path] },
  )
  render(
    <AppProviders queryClient={createTestQueryClient()}>
      <RouterProvider router={router} />
    </AppProviders>,
  )
  return { router, expire: () => (current = null) }
}

it.each(['alice', 'bob'])('starts %s on the dashboard after alice signed out on another page', async (next) => {
  open('/bots/7?tab=runs')
  expect(await screen.findByText('Bot')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
  await userEvent.click(await screen.findByRole('button', { name: `Sign in as ${next}` }))
  expect(await screen.findByText('Dashboard')).toBeInTheDocument()
})

it('goes on listening when signing out failed', async () => {
  open('/bots/7')
  await screen.findByText('Bot')
  vi.mocked(fetch).mockRejectedValueOnce(new TypeError('offline'))
  const before = Source.current
  await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
  await waitFor(() => expect(Source.current).not.toBe(before))
  expect(Source.current).not.toBeNull()
  expect(screen.getByText('Bot')).toBeInTheDocument()
})

it.each([
  { next: 'alice', page: 'Bot' },
  { next: 'bob', page: 'Dashboard' },
])('after the session of alice expired, $next lands on the page: $page', async ({ next, page }) => {
  const { expire } = open('/bots/7?tab=runs')
  await screen.findByText('Bot')
  expire()
  await userEvent.click(screen.getByRole('button', { name: 'Read' }))
  await userEvent.click(await screen.findByRole('button', { name: `Sign in as ${next}` }))
  expect(await screen.findByText(page)).toBeInTheDocument()
})

it('returns a user whose session expired after they had signed out and in again', async () => {
  const { router, expire } = open('/bots/7')
  await screen.findByText('Bot')
  await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Sign in as alice' }))
  await screen.findByText('Dashboard')
  await act(() => router.navigate('/bots/8'))
  expire()
  await userEvent.click(screen.getByRole('button', { name: 'Read' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Sign in as alice' }))
  expect(await screen.findByText('Bot')).toBeInTheDocument()
})

it('takes the notices and the open question of a user away with the session', async () => {
  const { expire } = open('/')
  await screen.findByText('Dashboard')
  await userEvent.click(screen.getByRole('button', { name: 'Buy' }))
  expect(await screen.findByText('Bought 10 AAPL')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Close' }))
  expect(await screen.findByRole('alertdialog', { name: 'Close the position in AAPL?' })).toBeInTheDocument()
  // Signed out in another tab: this one hears of it from the server.
  expire()
  act(() => Source.current?.onerror?.(new Event('error')))
  expect(await screen.findByRole('button', { name: 'Sign in as bob' })).toBeInTheDocument()
  expect(screen.queryByText(/AAPL/)).not.toBeInTheDocument()
})

it('goes on showing that an account was deleted', async () => {
  open('/')
  await screen.findByText('Dashboard')
  await userEvent.click(screen.getByRole('button', { name: 'Buy' }))
  await userEvent.click(screen.getByRole('button', { name: 'Leave for good' }))
  expect(await screen.findByRole('button', { name: 'Sign in as bob' })).toBeInTheDocument()
  expect(screen.getByText('Your account was deleted')).toBeInTheDocument()
  expect(screen.queryByText('Bought 10 AAPL')).not.toBeInTheDocument()
})
